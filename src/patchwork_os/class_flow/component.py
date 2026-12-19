# SPDX-License-Identifier: Apache-2.0
"""Lifecycle ownership scoped to a runtime."""

from __future__ import annotations

import hashlib
import json
import threading
from contextlib import ExitStack
from time import monotonic
from types import MappingProxyType
from typing import Any, Mapping

from ..config_loader import parse_manual_kv_pairs, read_json_object, resolve_locked_config
from .loggable import LoggableBase, _Sinks


class ComponentRegistry:
    def __init__(self):
        self._lock = threading.RLock()
        self._components = {}
        self._sinks = _Sinks()

    def register(self, component):
        with self._lock:
            if component.name in self._components:
                raise ValueError("duplicate component")
            self._components[component.name] = component

    def unregister(self, name, instance=None):
        with self._lock:
            component = self._components.get(name)
            if component is None or (instance is not None and component is not instance):
                return False
            del self._components[name]
            return True

    def snapshot(self):
        with self._lock:
            return {k: v for k, v in self._components.items() if v.ready}

    def get(self, name):
        return self.snapshot().get(name)

    lookup = get

    def list_components(self):
        return list(self.snapshot())

    def status_all(self):
        return {k: v.status_report() for k, v in self.snapshot().items()}

    def shutdown_all(self):
        results = [c.safe_shutdown() for c in reversed(self.snapshot().values())]
        return all(results)

    close = shutdown_all


def _freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(map(_freeze, value))
    return value


def _check_keys(base, layer):
    if isinstance(layer, dict) != isinstance(base, dict):
        raise ValueError("invalid configuration structure")
    if isinstance(layer, dict):
        if layer.keys() - base.keys():
            raise ValueError("unknown configuration key")
        for key, value in layer.items():
            _check_keys(base[key], value)


class FlowComponentBase(LoggableBase):
    def __init__(self, name: str | None = None, *, config: Mapping[str, Any] | None = None,
                 registry: ComponentRegistry | None = None, **logging):
        self.registry = registry if registry is not None else ComponentRegistry()
        values = dict(config or {})
        values.pop("_config_provenance", None)
        canonical = json.dumps(values, sort_keys=True, ensure_ascii=False, allow_nan=False,
                               separators=(",", ":"), default=dict).encode()
        self._config_digest = "sha256:" + hashlib.sha256(canonical).hexdigest()
        self.config = _freeze(values)
        self._cleanup = ExitStack()
        self._lifecycle_lock = threading.RLock()
        self._started = None
        self._elapsed = 0.0
        self._phase = "NEW"
        self._code = None
        super().__init__(name, _sinks=self.registry._sinks, **logging)
        self._cleanup.callback(self.close_logging)

    @classmethod
    def from_layers(cls, name, *, config_json, input_json=None, set_pairs=(),
                    required_locks=(), **kwargs):
        base = read_json_object(config_json, "config_json")
        layer = read_json_object(input_json, "input_json")
        cfg = resolve_locked_config(base, layer, set_pairs)
        if type(base["schema_version"]) is not int or not set(required_locks).issubset(
                base.get("security_locked_keys", ())):
            raise ValueError("invalid schema or missing locks")
        for overrides in (layer, parse_manual_kv_pairs(set_pairs)):
            if overrides.keys() & {"schema_version", "kind"}:
                raise ValueError("schema fields belong to the base layer")
            _check_keys(base, overrides)
        return cls(name, config=cfg, **kwargs)

    @property
    def ready(self):
        return self._phase == "READY"

    @property
    def uptime_seconds(self):
        return self._elapsed if self._started is None else monotonic() - self._started

    def status_report(self):
        return dict(id=self.name, phase=self._phase, ready=self.ready, code=self._code,
                    uptime_seconds=self.uptime_seconds, config_digest=self._config_digest)

    def add_cleanup(self, callback, *args, **kwargs):
        return self._cleanup.callback(callback, *args, **kwargs)

    def initialize(self):
        """Acquire resources. Register cleanup immediately after each acquisition."""

    def shutdown(self):
        """Run once on normal shutdown, before acquired resources unwind."""

    def _release(self):
        try:
            self._cleanup.close()
        except Exception:
            self._code = self._code or "CLEANUP_FAILED"
        finally:
            self.registry.unregister(self.name, self)
            if self._started is not None:
                self._elapsed = self.uptime_seconds
                self._started = None
            self._phase = "FAILED" if self._code else "STOPPED"

    def safe_initialize(self):
        with self._lifecycle_lock:
            if self._phase != "NEW":
                return self.ready
            self._phase = "STARTING"
            try:
                self.registry.register(self)
                if self.initialize() is False:
                    raise RuntimeError("start refused")
                self.log_event("lifecycle.init")
            except BaseException as exc:
                self._code = "INIT_FAILED"
                self._release()
                if not isinstance(exc, Exception):
                    raise
                return False
            self._started = monotonic()
            self._phase = "READY"
            return True

    def safe_shutdown(self):
        with self._lifecycle_lock:
            if self._phase not in {"NEW", "READY"}:
                return self._phase == "STOPPED"
            started = self.ready
            self._phase = "STOPPING"
            try:
                if started:
                    if self.shutdown() is False:
                        self._code = "SHUTDOWN_FAILED"
                    self.log_event("lifecycle.shutdown", status=self._code or "ok")
            except BaseException as exc:
                self._code = "SHUTDOWN_FAILED"
                if not isinstance(exc, Exception):
                    raise
            finally:
                self._release()
            return self._code is None

    def __enter__(self):
        if not self.safe_initialize():
            raise RuntimeError(f"initialization failed: {self._code}")
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self.safe_shutdown():
            message = f"shutdown failed: {self._code}"
            if exc is None:
                raise RuntimeError(message)
            exc.add_note(message)
