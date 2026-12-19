# SPDX-License-Identifier: Apache-2.0
"""Typed object references, attributed reads and opt-in JSON transfers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import uuid4

from ..fs_safety import assert_path_confined_no_symlink, atomic_write_bytes, is_cloud_offline_file


def _name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a nonempty name")
    return value


def _positive(value):
    if type(value) is not int or value < 1:
        raise ValueError("expected a positive integer")
    return value


def _canonical(value, limit):
    """Refuse implicit JSON key coercion, cycles and nonfinite numbers."""
    def check(obj, depth=0):
        if depth > 64:
            raise ValueError("JSON nesting limit")
        if type(obj) is dict:
            for key, child in obj.items():
                if type(key) is not str:
                    raise TypeError("expected a string key")
                check(child, depth + 1)
        elif type(obj) in (tuple, list):
            for child in obj:
                check(child, depth + 1)
        elif obj is not None and type(obj) not in (str, bool, int, float):
            raise TypeError("expected a JSON value")

    check(value)
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode("utf-8")
    if len(raw) > limit:
        raise ValueError("value exceeds byte budget")
    return raw


@dataclass(frozen=True)
class ObjectLineageEdge:
    key: str
    type_name: str
    producer: str
    consumers: tuple[str, ...]
    version: int
    recorded_utc: str


@dataclass(frozen=True)
class CrossProcessEnvelope:
    schema_version: int
    codec: str
    key: str
    producer: str
    run_id: str
    trace_id: str
    payload: Any
    sha256: str
    size_bytes: int
    consumers: tuple[str, ...] = ()

    def _bytes(self, limit):
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("unsupported envelope version")
        obj = dict(schema_version=self.schema_version, key=_name(self.key),
                   codec=_name(self.codec), producer=_name(self.producer),
                   run_id=_name(self.run_id), trace_id=_name(self.trace_id),
                   payload=self.payload)
        if self.consumers:
            obj["consumers"] = [_name(c) for c in self.consumers]
        return _canonical(obj, limit)


def verify_envelope(envelope: CrossProcessEnvelope, *, expected_digest=None,
                    max_bytes=1048576) -> bool:
    """Check the exact value and provenance. Pin a digest for untrusted transfers."""
    raw = envelope._bytes(max_bytes)
    digest = hashlib.sha256(raw).hexdigest()
    if (digest != envelope.sha256 or type(envelope.size_bytes) is not int
            or len(raw) != envelope.size_bytes
            or (expected_digest is not None and expected_digest != digest)):
        raise ValueError("envelope integrity mismatch")
    return True


class FlowContext:
    """One run. Bind once per key, pass the object itself and journal successful reads."""

    def __init__(self, *, run_id=None, trace_id=None, max_bindings=1024, max_reads=8192,
                 artifact_dir=None, max_envelope_bytes=1048576):
        self.run_id = _name(run_id if run_id is not None else uuid4().hex)
        self.trace_id = _name(trace_id if trace_id is not None else uuid4().hex)
        self._pid = os.getpid()
        self._lock = threading.RLock()
        self._start = monotonic()
        self._objects = {}
        self._edges = {}
        self._reads = []
        self._read_count = 0
        self._results = {}
        self._max_bindings = _positive(max_bindings)
        self._max_reads = _positive(max_reads)
        self._max_bytes = _positive(max_envelope_bytes)
        self._artifacts = Path(artifact_dir).absolute() if artifact_dir is not None else None
        self._codecs = {}
        self.upstream = {}

    def _local(self):
        if self._pid != os.getpid():
            raise RuntimeError("cross-process access requires an envelope")

    @property
    def elapsed_seconds(self):
        return monotonic() - self._start

    def for_actor(self, component_id):
        return _Actor(self, _name(component_id))

    def _validate(self, key, obj, producer):
        self._local()
        _name(key)
        _name(producer)
        if obj is None or key in self._objects:
            raise ValueError("empty or duplicate binding")
        if len(self._objects) >= self._max_bindings:
            raise OverflowError("binding budget exhausted")

    def put_obj(self, key, obj, *, producer):
        with self._lock:
            self._validate(key, obj, producer)
            self._objects[key] = obj
            self._edges[key] = ObjectLineageEdge(
                key, type(obj).__name__, producer, (), len(self._objects),
                datetime.now(timezone.utc).isoformat())

    def _journal(self, key, consumer):
        edge = self._edges[key]
        self._reads.append(dict(run_id=self.run_id, key=key, binding=edge.version,
                                producer=edge.producer, consumer=consumer,
                                read_index=len(self._reads) + 1))
        self._edges[key] = replace(edge, consumers=(*edge.consumers, consumer))

    def _read(self, key, expected_type, default, required, consumer, stage=None):
        self._local()
        with self._lock:
            if stage is not None and stage.closed:
                raise RuntimeError("stage has ended")
            if _name(key) not in self._objects or (stage and key not in stage.available):
                if required:
                    raise KeyError(key)
                return default
            obj = self._objects[key]
            if expected_type is not None and not isinstance(obj, expected_type):
                raise TypeError("wrong binding type")
            if self._read_count >= self._max_reads:
                raise OverflowError("read budget exhausted")
            self._read_count += 1
            if stage is None:
                self._journal(key, consumer)
            else:
                stage.reads.append(key)
            return obj

    def get_obj(self, key, expected_type=None, default=None, *, consumer="owner"):
        return self._read(key, expected_type, default, False, _name(consumer))

    def require_obj(self, key, expected_type, *, consumer="owner"):
        return self._read(key, expected_type, None, True, _name(consumer))

    def lineage(self):
        with self._lock:
            return tuple(self._edges.values())

    def reads(self):
        with self._lock:
            return tuple(r.copy() for r in self._reads)

    def set_step_result(self, key, result):
        with self._lock:
            self._results[_name(key)] = result

    def get_step_result(self, key, default=None):
        with self._lock:
            return self._results.get(key, default)

    def _stage_inputs(self):
        with self._lock:
            return dict(self._objects)

    def _merge(self, actors, admitted):
        """Journal every attempt, then publish the valid subset together or none."""
        with self._lock:
            writes = []
            for actor in actors:
                stage = actor._stage
                stage.writable = False
                stage.closed = True
                for key in stage.reads:
                    self._journal(key, actor.name)
                if actor.name in admitted:
                    writes.extend((k, v, actor.name) for k, v in stage.pending.items())
            if len({k for k, _, _ in writes}) != len(writes):
                raise ValueError("colliding outputs")
            if len(writes) + len(self._objects) > self._max_bindings:
                raise OverflowError("binding budget exhausted")
            for key, obj, producer in writes:
                self._validate(key, obj, producer)
            for key, obj, producer in writes:
                self.put_obj(key, obj, producer=producer)

    # Codecs are explicit, local registrations. A payload can never name a module to load.
    def register_codec(self, cls, tag, encoder, decoder):
        if not isinstance(cls, type) or not callable(encoder) or not callable(decoder):
            raise TypeError("invalid codec")
        with self._lock:
            if not re.fullmatch(r"[\w.-]+\.v[1-9][0-9]*", tag, re.ASCII) or tag in self._codecs:
                raise ValueError("expected a unique versioned codec")
            self._codecs[tag] = (cls, encoder, decoder)

    def export_envelope(self, key, serializer=None, *, codec=None):
        self._local()
        with self._lock:
            obj, edge = self._objects[key], self._edges[key]
            if serializer is None:
                matches = [(tag, enc) for tag, (cls, enc, _) in self._codecs.items()
                           if type(obj) is cls and codec in (None, tag)]
                if len(matches) != 1:
                    raise TypeError("register a unique codec or supply a serializer")
                codec, serializer = matches[0]
        payload = json.loads(_canonical(serializer(obj), self._max_bytes))
        env = CrossProcessEnvelope(1, codec or "json.v1", key, edge.producer, self.run_id,
                                   self.trace_id, payload, "", 0, edge.consumers)
        raw = env._bytes(self._max_bytes)
        return replace(env, sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw))

    verify_envelope = staticmethod(verify_envelope)

    def _artifact(self, digest, *, publish=None):
        root = self._artifacts
        if root is None or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("artifact directory and digest required")
        assert_path_confined_no_symlink(root.anchor, root)
        if publish is not None:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix" and (root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid()):
            raise ValueError("private artifact directory required")
        path = assert_path_confined_no_symlink(root, root / digest)
        if publish is not None and not path.exists():
            atomic_write_bytes(path, publish)
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or is_cloud_offline_file(path)
                or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("expected a regular file")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb") as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                raise ValueError("artifact changed")
            data = stream.read(self._max_bytes + 1)
        if len(data) > self._max_bytes or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("artifact integrity mismatch")
        return data

    def cross_process_envelope(self, key, *, codec=None):
        envelope = self.export_envelope(key, codec=codec)
        self._artifact(envelope.sha256, publish=envelope._bytes(self._max_bytes))
        return envelope

    def import_envelope(self, envelope, *, expected_digest):
        self._local()
        if not isinstance(expected_digest, str):
            raise ValueError("expected independent digest")
        verify_envelope(envelope, expected_digest=expected_digest, max_bytes=self._max_bytes)
        raw = self._artifact(expected_digest)
        if raw != envelope._bytes(self._max_bytes) or envelope.codec not in self._codecs:
            raise ValueError("unregistered codec or metadata mismatch")
        cls, _, decoder = self._codecs[envelope.codec]
        obj = decoder(json.loads(raw)["payload"])
        if type(obj) is not cls:
            raise TypeError("decoder returned the wrong class")
        with self._lock:
            self.put_obj(envelope.key, obj, producer=envelope.producer)
            self.upstream[envelope.key] = (envelope.run_id, envelope.trace_id, expected_digest)
        return obj


class _Stage:
    def __init__(self, available, cancelled):
        self.available = available
        self.cancelled = cancelled
        self.reads = []
        self.pending = {}
        self.writable = False
        self.closed = False


class _Actor:
    """A bound view has no factory for issuing other actor identities."""

    def __init__(self, context, name, stage=None):
        self._context = context
        self._stage = stage
        self._name = name
        self.run_id = context.run_id
        self.trace_id = context.trace_id

    @property
    def name(self):
        return self._name

    @property
    def cancelled(self):
        return self._stage is not None and self._stage.cancelled.is_set()

    def get_obj(self, key, expected_type=None, default=None):
        return self._context._read(key, expected_type, default, False, self.name, self._stage)

    def require_obj(self, key, expected_type):
        return self._context._read(key, expected_type, None, True, self.name, self._stage)

    def get_step_result(self, key, default=None):
        return self._context.get_step_result(key, default)

    def put_obj(self, key, obj, *, producer=None):
        if producer is not None and producer != self.name:
            raise ValueError("producer must match the bound actor")
        if self._stage is None:
            return self._context.put_obj(key, obj, producer=self.name)
        if not self._stage.writable:
            raise PermissionError("binding writes disabled")
        with self._context._lock:
            self._context._validate(key, obj, self.name)
            if key in self._stage.pending:
                raise ValueError("duplicate proposal")
            self._stage.pending[key] = obj
