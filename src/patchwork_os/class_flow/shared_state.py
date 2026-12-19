# SPDX-License-Identifier: Apache-2.0
"""A single writer publishes bounded histories and detached JSON snapshots."""

from __future__ import annotations

import json
import threading
from collections import deque

from .context import _canonical, _name, _positive


class SharedStateStore:
    def __init__(self, capacity=256, *, capacities=None, max_keys=10000,
                 max_value_bytes=8388608, max_capacity=100000):
        self._owner = threading.current_thread()
        self._lock = threading.RLock()
        self._max_keys = _positive(max_keys)
        self._max_bytes = _positive(max_value_bytes)
        self._capacity = _positive(capacity) if capacities is None else None
        sizes = {} if capacities is None else dict(capacities)
        if len(sizes) > max_keys or max([self._capacity or 0, *sizes.values()]) > max_capacity:
            raise ValueError("ring budget exceeded")
        self._rings = {_name(k): deque(maxlen=_positive(n)) for k, n in sizes.items()}
        self._snapshots = {}
        self._version = 0

    def _prepare(self, key, value, container):
        if threading.current_thread() is not self._owner:
            raise PermissionError("only the creating thread can publish state")
        if _name(key) not in container and len(self._snapshots) + len(self._rings) >= self._max_keys:
            raise OverflowError("state key limit")
        return _canonical(value, self._max_bytes)

    @property
    def version(self):
        with self._lock:
            return self._version

    def append_record(self, stream, record):
        with self._lock:
            raw = self._prepare(stream, record, self._rings)
            if stream not in self._rings:
                if self._capacity is None:
                    raise KeyError(stream)
                self._rings[stream] = deque(maxlen=self._capacity)
            self._rings[stream].append(raw)
            self._version += 1
            return self._version

    def set_snapshot(self, key, value):
        with self._lock:
            self._snapshots[key] = self._prepare(key, value, self._snapshots)
            self._version += 1
            return self._version

    def get_records(self, stream, limit=None):
        with self._lock:
            items = list(self._rings.get(stream, ()))
        if limit is not None:
            items = items[-_positive(limit):]
        return list(map(json.loads, items))

    def get_snapshot(self, key, default=None):
        with self._lock:
            raw = self._snapshots.get(key)
        return default if raw is None else json.loads(raw)

    def to_dict(self):
        with self._lock:
            return dict(schema_version=1, version=self._version,
                        capacities={k: v.maxlen for k, v in self._rings.items()},
                        rings={k: self.get_records(k) for k in self._rings},
                        snapshots={k: json.loads(v) for k, v in self._snapshots.items()})

    @classmethod
    def from_dict(cls, doc, **limits):
        if (type(doc) is not dict or doc.keys() != {
                "schema_version", "version", "capacities", "rings", "snapshots"}
                or type(doc["schema_version"]) is not int or doc["schema_version"] != 1
                or type(doc["version"]) is not int or doc["version"] < 0
                or any(type(doc[k]) is not dict for k in ("capacities", "rings", "snapshots"))
                or doc["rings"].keys() != doc["capacities"].keys()):
            raise ValueError("invalid state document")
        store = cls(capacities=doc["capacities"], **limits)
        for name, records in doc["rings"].items():
            if type(records) is not list or len(records) > doc["capacities"][name]:
                raise ValueError("malformed ring")
            for record in records:
                store.append_record(name, record)
        for key, value in doc["snapshots"].items():
            store.set_snapshot(key, value)
        if store.version > doc["version"]:
            raise ValueError("state version behind record count")
        store._version = doc["version"]
        return store

    def read_only(self):
        return ReadOnlyStateView(self)


class ReadOnlyStateView:
    """A capability for cooperating readers, not a sandbox for untrusted code."""

    __slots__ = ("__store",)

    def __init__(self, store: SharedStateStore):
        self.__store = store

    @property
    def version(self):
        return self.__store.version

    def get_records(self, stream, limit=None):
        return self.__store.get_records(stream, limit)

    def get_snapshot(self, key, default=None):
        return self.__store.get_snapshot(key, default)

    def to_dict(self):
        return self.__store.to_dict()
