# SPDX-License-Identifier: Apache-2.0
"""Instance-owned logging with task-local nesting and optional JSON lines."""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from abc import ABC
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import IntEnum
from pathlib import Path
from typing import TextIO
from uuid import uuid4


class LogLevel(IntEnum):
    DEBUG = logging.DEBUG
    INFO = logging.INFO
    SUCCESS = logging.INFO + 5
    WARNING = logging.WARNING
    ERROR = logging.ERROR
    CRITICAL = logging.CRITICAL


@dataclass(frozen=True)
class LogSymbols:
    debug: str = "[DBG]"
    info: str = "[INF]"
    warning: str = "[WRN]"
    error: str = "[ERR]"
    critical: str = "[CRT]"
    success: str = "[OK ]"

    def for_level(self, level: LogLevel, unicode: bool = False) -> str:
        if unicode:
            return dict(zip(LogLevel, ("\u2699", "\u2139", "\u2713", "\u26a0",
                                       "\u2717", "\u203c")))[level]
        return getattr(self, LogLevel(level).name.lower())

    @staticmethod
    def arrow(depth: int, unicode: bool = False) -> str:
        marker = "\u2192" if unicode else "->"
        return marker * min(depth, 6) + (f"(+{depth - 6})" if depth > 6 else "")


def _safe(value) -> str:
    if isinstance(value, BaseException):
        return type(value).__name__
    text = str(value)[:1024]
    if re.search(r"(?i)\b(bearer|token|password|secret|authorization|cookie)\b", text):
        return "[redacted]"
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


class _Human(logging.Formatter):
    def __init__(self, encoding, symbols, unicode_symbols):
        super().__init__()
        self.encoding = encoding or "ascii"
        self.symbols = symbols
        self.unicode_symbols = unicode_symbols

    def format(self, record):
        row = record.event
        prefix = self.symbols.for_level(record.levelno, self.unicode_symbols)
        arrow = self.symbols.arrow(row["call_depth"], self.unicode_symbols)
        text = (f"{prefix} {row['component']} {row['run_id']} {row['trace_id']} "
                f"{arrow} {row['event_kind']}")
        return text.encode(self.encoding, "backslashreplace").decode(self.encoding)


class _JsonLines(logging.Formatter):
    """One sequence counter per owned file, serialized by the handler lock."""

    def __init__(self):
        super().__init__()
        self.sequence = 0

    def format(self, record):
        self.sequence += 1
        return json.dumps(dict(record.event, seq=self.sequence), allow_nan=False)


class _Sinks:
    """Share file handles within one runtime. Console streams stay caller-owned."""

    def __init__(self):
        self._files = {}
        self._lock = threading.RLock()

    def acquire(self, path, formatter):
        key = Path(path).resolve()
        with self._lock:
            handler, refs = self._files.get(key, (None, 0))
            if handler is None:
                handler = logging.FileHandler(key, encoding="utf-8")
                handler.setFormatter(formatter)
            elif type(handler.formatter) is not type(formatter):
                raise ValueError("a file can only have one log format")
            self._files[key] = handler, refs + 1
            return handler

    def release(self, handler):
        if isinstance(handler, logging.FileHandler):
            key = Path(handler.baseFilename)
            with self._lock:
                _, refs = self._files[key]
                if refs > 1:
                    self._files[key] = handler, refs - 1
                    return
                del self._files[key]
        handler.close()


class LoggableBase(ABC):
    def __init__(self, name: str | None = None, *, level=LogLevel.INFO,
                 unicode_symbols=False, stream: TextIO | None = None,
                 console=False, log_file=None, jsonl_path=None, run_id=None,
                 trace_id=None, _sinks=None):
        self.name = self.component_id = name or type(self).__name__
        self.run_id = run_id or uuid4().hex
        self.trace_id = trace_id or uuid4().hex
        self._depth = ContextVar("depth", default=0)
        self._log_lock = threading.RLock()
        self._sinks = _sinks or _Sinks()
        self.symbols = LogSymbols()
        self.unicode_symbols = unicode_symbols
        self.logger = logging.Logger(self.name, level=level)
        self.logger.propagate = False
        try:
            if stream is not None or console:
                stream = sys.stderr if stream is None else stream
                handler = logging.StreamHandler(stream)
                handler.setFormatter(_Human(getattr(stream, "encoding", None),
                                            self.symbols, unicode_symbols))
                self.logger.addHandler(handler)
            if log_file is not None:
                fmt = _Human("utf-8", self.symbols, unicode_symbols)
                self.logger.addHandler(self._sinks.acquire(log_file, fmt))
            if jsonl_path is not None:
                self.logger.addHandler(self._sinks.acquire(jsonl_path, _JsonLines()))
        except BaseException:
            self.close_logging()
            raise

    @property
    def depth(self):
        return self._depth.get()

    def push_depth(self):
        self._depth.set(self.depth + 1)
        return self.depth

    def pop_depth(self):
        self._depth.set(max(0, self.depth - 1))
        return self.depth

    def _compact_depth_arrow(self, depth=None):
        return self.symbols.arrow(self.depth if depth is None else depth, self.unicode_symbols)

    @contextmanager
    def depth_scope(self, label=None):
        token = self._depth.set(self.depth + 1)
        try:
            yield self
        finally:
            self._depth.reset(token)

    span = depth_scope

    def log(self, level, event, **fields):
        level = LogLevel(level)
        if not self.logger.isEnabledFor(level) or not self.logger.handlers:
            return
        row = {}
        for key, value in fields.items():
            if re.search("token|secret|cookie|auth|password", key, re.I):
                continue
            if value is None or type(value) in (bool, int, float):
                row[key] = value
            elif isinstance(value, str):
                row[key] = _safe(value)
            else:
                raise TypeError("log fields must be scalar")
        row.update(schema="pwos-class-flow-telemetry-v1",
                   ts_utc=datetime.now(timezone.utc).isoformat(),
                   trace_id=row.get("trace_id", _safe(self.trace_id)),
                   run_id=row.get("run_id", _safe(self.run_id)),
                   thread_id=threading.get_ident(), component=_safe(self.name),
                   component_class=type(self).__name__, event_kind=_safe(event),
                   call_depth=self.depth, level=level.name)
        row.setdefault("status", "ok")
        row.setdefault("duration_ms", 0)
        row.setdefault("state_version", 0)
        json.dumps(row, allow_nan=False)
        with self._log_lock:
            if self.logger.handlers:
                self.logger.log(level, row["event_kind"], extra={"event": row})

    def log_event(self, event_kind, **fields):
        self.log(LogLevel.INFO, event_kind, **fields)

    log_info = log_event

    def log_debug(self, event, **fields):
        self.log(LogLevel.DEBUG, event, **fields)

    def log_success(self, event, **fields):
        self.log(LogLevel.SUCCESS, event, **fields)

    def log_warning(self, event, **fields):
        self.log(LogLevel.WARNING, event, **fields)

    def log_error(self, event, **fields):
        self.log(LogLevel.ERROR, event, **fields)

    def log_critical(self, event, **fields):
        self.log(LogLevel.CRITICAL, event, **fields)

    def close_logging(self):
        errors = []
        with self._log_lock:
            for handler in self.logger.handlers[:]:
                self.logger.removeHandler(handler)
                try:
                    self._sinks.release(handler)
                except Exception as exc:
                    errors.append(exc)
        if errors:
            raise ExceptionGroup("logging close failed", errors)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close_logging()


class LoggingMixin:
    """Delegate to an existing owner. Detaching never closes its handlers."""

    def bind_logging(self, logger: LoggableBase):
        self._logging_owner = logger

    def log(self, level, event, **fields):
        self._logging_owner.log(level, event, **fields)

    def span(self, label):
        return self._logging_owner.span(label)

    def close_logging(self):
        self._logging_owner = None
