# SPDX-License-Identifier: Apache-2.0
"""Owned echo panes. Only the coordinator issues commands and grants."""
from __future__ import annotations

import codecs
from collections import deque
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from time import monotonic
from typing import Any, Mapping

from .class_flow import FlowComponentBase


class CmdError(Exception):
    """A stable public error, with no request or OS details."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def _windows_job(child):
    """Own the process tree, including on abrupt server exit."""
    import ctypes as ct
    from ctypes import wintypes as win

    class BasicLimits(ct.Structure):
        _fields_ = [
            ("process_time", ct.c_int64), ("job_time", ct.c_int64),
            ("flags", win.DWORD), ("min_set", ct.c_size_t), ("max_set", ct.c_size_t),
            ("processes", win.DWORD), ("affinity", ct.c_size_t),
            ("priority", win.DWORD), ("scheduling", win.DWORD),
        ]

    class ExtendedLimits(ct.Structure):
        _fields_ = [
            ("basic", BasicLimits), ("io_counters", ct.c_uint64 * 6),
            ("memory_limits", ct.c_size_t * 4),
        ]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (ct.c_void_p, win.LPCWSTR)
    kernel.CreateJobObjectW.restype = win.HANDLE
    kernel.SetInformationJobObject.argtypes = (win.HANDLE, ct.c_int, ct.c_void_p, win.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (win.HANDLE, win.HANDLE)
    kernel.CloseHandle.argtypes = (win.HANDLE,)
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ct.WinError(ct.get_last_error())

    def close():
        if not kernel.CloseHandle(job):
            raise ct.WinError(ct.get_last_error())

    # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE and JobObjectExtendedLimitInformation.
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000
    try:
        if not kernel.SetInformationJobObject(job, 9, ct.byref(limits), ct.sizeof(limits)):
            raise ct.WinError(ct.get_last_error())
        # The fixed worker blocks on stdin. No input is admitted before assignment.
        if not kernel.AssignProcessToJobObject(job, int(child._handle)):
            raise ct.WinError(ct.get_last_error())
    except BaseException:
        close()
        raise
    return close


class _EchoProcess:
    """Pipe or raw PTY transport for the same isolated, package-owned worker."""

    def __init__(self, profile: str, state_dir: Path, timeout: float, cols: int, rows: int):
        self.master = None
        self._close_job = None
        self._termination = threading.Lock()
        self.timeout = timeout
        slave = None
        try:
            if profile == "pty-echo":
                if os.name != "posix":
                    raise CmdError(503, "PTY_UNAVAILABLE")
                import pty
                import termios
                import tty

                self.master, slave = pty.openpty()
                tty.setraw(slave)
                termios.tcsetwinsize(slave, (rows, cols))
            env = {"SystemRoot": os.environ["SystemRoot"]} if os.name == "nt" else {}
            self.child = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-B", "-I", "-S", "-u",
                 str(Path(__file__).with_name("_echo_worker.py"))],
                shell=False, close_fds=True, env=env, cwd=state_dir, bufsize=0,
                stdin=subprocess.PIPE if slave is None else slave,
                stdout=subprocess.PIPE if slave is None else slave,
                stderr=subprocess.DEVNULL,
                start_new_session=os.name == "posix",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except BaseException:
            if self.master is not None:
                os.close(self.master)
            raise
        finally:
            if slave is not None:
                os.close(slave)
        if os.name == "nt":
            try:
                self._close_job = _windows_job(self.child)
            except BaseException:
                self.close()
                raise

    def read(self, size: int) -> bytes:
        fd = self.master if self.master is not None else self.child.stdout.fileno()
        return os.read(fd, size)

    def write(self, data: bytes) -> int:
        fd = self.master if self.master is not None else self.child.stdin.fileno()
        return os.write(fd, data)

    def resize(self, cols: int, rows: int) -> None:
        if self.master is not None:
            import termios

            termios.tcsetwinsize(self.master, (rows, cols))

    def reap(self) -> None:
        # Serialize reader-side wait with group termination. Reaping in the
        # middle of poll -> killpg would allow the process id to be reused.
        with self._termination, suppress(subprocess.TimeoutExpired):
            self.child.wait(timeout=self.timeout)

    def close(self, *workers: threading.Thread | None) -> None:
        with self._termination:
            if self._close_job is not None:
                self._close_job()
                self._close_job = None
            if self.child.poll() is None:
                if os.name == "posix":
                    # This worker keeps no persistent data to flush.
                    with suppress(ProcessLookupError):
                        os.killpg(self.child.pid, signal.SIGKILL)
                else:
                    self.child.kill()
            self.child.wait(timeout=self.timeout)
        # EOF wakes both transports. Never recycle a descriptor while an
        # outstanding operation can still issue a read or write against it.
        for worker in workers:
            if worker is not None and worker.ident is not None:
                worker.join(self.timeout)
                if worker.is_alive():
                    raise CmdError(503, "CLEANUP_INCOMPLETE")
        if self.master is not None:
            os.close(self.master)
            self.master = None
        for stream in (self.child.stdin, self.child.stdout):
            if stream is not None:
                stream.close()


@dataclass(frozen=True)
class _Grant:
    page: str
    lease: str
    expires: float


class _History:
    """Replay can outlive its pane without retaining process or thread handles."""

    def __init__(self, pane_id: str, birth: str, limits: Mapping[str, Any]):
        self.id = pane_id
        self.birth = birth
        self.limits = limits
        self._history_lock = threading.Lock()
        self._history = deque()
        self._bytes = self._cursor = 0
        self.closed = False

    def status(self) -> tuple[int, bool]:
        with self._history_lock:
            return self._cursor, self.closed

    def append(self, text: str, kind: str = "output") -> None:
        limit = self.limits["max_scrollback_bytes"]
        data = text.encode()
        with self._history_lock:
            if len(data) > limit:
                # A partial UTF-8 character can straddle two capped reads.
                text = data[-limit:].decode("utf-8", "ignore")
                data = text.encode()
                self._cursor += 1
                self._history.clear()
                self._bytes = 0
            self._cursor += 1
            self._history.append((self._cursor, kind, text, len(data)))
            self._bytes += len(data)
            while self._bytes > limit or len(self._history) > self.limits["ring_records"]:
                self._bytes -= self._history.popleft()[3]
            self.closed = kind == "closed"

    def output(self, after: int) -> dict:
        if type(after) is not int or after < 0:
            raise CmdError(400, "INVALID_CURSOR")
        with self._history_lock:
            if after > self._cursor:
                raise CmdError(409, "FUTURE_CURSOR")
            rows = list(self._history)
            cursor, closed = self._cursor, self.closed
        if rows and after < rows[0][0] - 1:
            rows.insert(0, (rows[0][0] - 1, "reset", "", 0))
        events = [
            {"id": self.id, "birth": self.birth, "seq": seq, "kind": kind, "text": text}
            for seq, kind, text, _ in rows if seq > after
        ]
        return {"events": events, "next": cursor, "closed": closed}


class _Pane:
    """The reader publishes to a separate lock so a blocked client never owns it."""

    def __init__(self, profile: str, state_dir: Path, limits: Mapping[str, Any]):
        self.id = secrets.token_hex(16)
        self.birth = secrets.token_hex(16)
        self.profile = profile
        self.limits = limits
        self.cols, self.rows = (min(max(size, limits[key][0]), limits[key][1])
                               for size, key in ((80, "cols"), (24, "rows")))
        self.grant: _Grant | None = None
        self.next_seq = 1
        self.history = _History(self.id, self.birth, limits)
        self._reader = threading.Thread(target=self._read, name="pane-reader")
        self._writer = None
        self.adapter = _EchoProcess(profile, state_dir, limits["shutdown_seconds"], self.cols, self.rows)
        try:
            self._reader.start()
        except BaseException:
            self.adapter.close()
            raise

    def alive(self) -> bool:
        return (self.adapter.child.poll() is None or self._reader.is_alive()
                or (self._writer is not None and self._writer.is_alive()))

    def _read(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")()
        size = min(self.limits["chunk_bytes"], self.limits["max_scrollback_bytes"])
        try:
            while data := self.adapter.read(size):
                if text := decoder.decode(data):
                    self.history.append(text)
        except (OSError, UnicodeDecodeError):
            # PTYs signal EOF with EIO. Stop on malformed UTF-8 too.
            pass
        finally:
            self.history.append("", "closed")
            self.adapter.reap()

    def write(self, data: bytes, page: str, lease: str) -> None:
        # A full pipe cannot block revocation forever. Never retry uncertain bytes.
        outcome = Future()

        def send():
            try:
                _check_lease(self, page, lease)
                outcome.set_result(self.adapter.write(data))
            except Exception as exc:
                outcome.set_exception(exc)

        self._writer = threading.Thread(target=send, name="pane-write")
        self._writer.start()
        self._writer.join(self.limits["request_seconds"])
        if outcome.done() and isinstance(outcome.exception(), CmdError):
            raise outcome.exception()
        if not outcome.done() or outcome.exception() or outcome.result() != len(data):
            self.grant = None
            if not outcome.done():
                self.close()
            raise CmdError(503, "DELIVERY_UNCERTAIN")

    def close(self) -> None:
        self.grant = None
        self.adapter.close(self._reader, self._writer)
        if self.alive():
            raise CmdError(503, "CLEANUP_INCOMPLETE")

    def metadata(self, page: str | None = None) -> dict:
        grant = self.grant
        cursor, closed = self.history.status()
        return {
            "id": self.id, "birth": self.birth, "profile": self.profile, "owned": True,
            "state": "closed" if closed else "running",
            "read_only": closed or not (grant and grant.page == page and monotonic() < grant.expires),
            "cols": self.cols, "rows": self.rows, "last_seq": cursor,
            "virtual": self.adapter.master is None,
        }


def _require_fields(body: dict, fields: set[str]) -> None:
    if body.keys() != fields:
        raise CmdError(400, "INVALID_REQUEST")


def _check_lease(pane: _Pane, page: str, lease: Any) -> None:
    grant = pane.grant
    if not (grant and grant.page == page and monotonic() < grant.expires
            and isinstance(lease, str) and lease.isascii()
            and secrets.compare_digest(lease, grant.lease)):
        raise CmdError(423, "READ_ONLY")


class TerminalPaneManager(FlowComponentBase):
    """Per-runtime admission and serialized control for a bounded set of panes."""

    def __init__(self, name: str = "TerminalPaneManager", *, config, state_dir: Path, **options):
        super().__init__(name, config=config, **options)
        self._state_dir = state_dir
        self._limits = self.config["limits"]
        self._gate = threading.RLock()
        self._active: dict[str, _Pane] = {}
        self._retired: dict[str, _History] = {}
        self._stopped = False
        self.launched_count = 0

    def initialize(self) -> None:
        # Keep service files out of the worker cwd. A different directory
        # alone does not isolate two processes running as the same user.
        directory = TemporaryDirectory(prefix="workers-", dir=self._state_dir)
        self.add_cleanup(directory.cleanup)
        self._work_dir = Path(directory.name)

    @property
    def orphan_count(self) -> int:
        with self._gate:
            return sum(pane.alive() for pane in self._active.values())

    def _retire(self, pane: _Pane) -> None:
        pane.close()
        self._retired[pane.id] = self._active.pop(pane.id).history
        while len(self._retired) > self._limits["closed_panes"]:
            self._retired.pop(next(iter(self._retired)))

    def _collect(self) -> None:
        for pane in list(self._active.values()):
            if pane.history.closed or pane.adapter.child.poll() is not None:
                self._retire(pane)

    def launch(self, profile: str) -> dict:
        if profile not in ("echo-worker", "pty-echo") or profile not in self.config["profiles"]:
            raise CmdError(403, "PROFILE_REFUSED")
        with self._gate:
            if self._stopped or not self.ready:
                raise CmdError(503, "UNAVAILABLE")
            self._collect()
            if len(self._active) >= self._limits["max_panes"]:
                raise CmdError(429, "CAPACITY")
            try:
                pane = _Pane(profile, self._work_dir, self._limits)
            except (OSError, ImportError, subprocess.SubprocessError) as exc:
                raise CmdError(503, "ADAPTER_UNAVAILABLE") from exc
            self._active[pane.id] = pane
            self.launched_count += 1
            return pane.metadata()

    def panes(self, page: str) -> list[dict]:
        with self._gate:
            self._collect()
            return [pane.metadata(page) for pane in self._active.values()]

    def output(self, pane_id: str, birth: str, after: int = 0) -> dict:
        with self._gate:
            pane = self._active.get(pane_id)
            history = pane.history if pane else self._retired.get(pane_id)
            if history is None:
                raise CmdError(404, "NOT_FOUND")
            if birth != history.birth:
                raise CmdError(409, "STALE_BIRTH")
        return history.output(after)

    def revoke_page(self, page: str) -> None:
        with self._gate:
            for pane in self._active.values():
                if pane.grant and pane.grant.page == page:
                    pane.grant = None

    def _control(self, pane: _Pane, body: dict, page: str) -> dict:
        if body.get("action") == "revoke":
            _require_fields(body, {"action", "birth", "lease"})
            _check_lease(pane, page, body["lease"])
            pane.grant = None
            return {"read_only": True, "expires_in_ms": 0}
        _require_fields(body, {"action", "birth"})
        if body["action"] != "grant":
            raise CmdError(400, "INVALID_REQUEST")
        if pane.grant and monotonic() < pane.grant.expires:
            raise CmdError(423, "READ_ONLY")
        duration = self._limits["grant_seconds"]
        lease = secrets.token_urlsafe(32)
        pane.grant = _Grant(page, lease, monotonic() + duration)
        pane.next_seq = 1
        receipt = hashlib.sha256(f"{pane.id}:{pane.birth}:{lease}".encode()).hexdigest()
        return {"read_only": False, "lease": lease, "next_seq": 1,
                "expires_in_ms": int(1000 * duration), "receipt_sha256": receipt}

    def act(self, pane_id: str, action: str, body: dict, page: str) -> dict:
        """Hold the gate through the actual effect, including bounded writes."""
        with self._gate:
            if self._stopped or not self.ready or not page:
                raise CmdError(403, "FORBIDDEN")
            self._collect()
            pane = self._active.get(pane_id)
            if pane is None:
                raise CmdError(404, "NOT_FOUND")
            if action != "control" and not pane.grant:
                raise CmdError(423, "READ_ONLY")
            if body.get("birth") != pane.birth:
                raise CmdError(409, "STALE_BIRTH")
            if action == "control":
                return self._control(pane, body, page)
            _check_lease(pane, page, body.get("lease"))
            if type(body.get("seq")) is not int:
                raise CmdError(400, "INVALID_REQUEST")
            if body["seq"] != pane.next_seq:
                raise CmdError(409, "STALE_SEQUENCE")
            common = {"birth", "lease", "seq"}
            if action == "keys":
                _require_fields(body, common | {"text"})
                text = body["text"]
                if not isinstance(text, str) or not text or any(
                    not char.isprintable() and char not in "\r\n\t\b" for char in text
                ):
                    raise CmdError(400, "INVALID_TEXT")
                data = text.encode()
                if len(data) > self._limits["max_key_bytes"]:
                    raise CmdError(400, "INVALID_TEXT")
                pane.write(data, page, body["lease"])
                result = {"accepted_bytes": len(data)}
            elif action == "resize":
                _require_fields(body, common | {"cols", "rows"})
                for key in ("cols", "rows"):
                    low, high = self._limits[key]
                    if type(body[key]) is not int or not low <= body[key] <= high:
                        raise CmdError(400, "INVALID_SIZE")
                pane.adapter.resize(body["cols"], body["rows"])
                pane.cols, pane.rows = body["cols"], body["rows"]
                result = {"cols": pane.cols, "rows": pane.rows, "virtual": pane.adapter.master is None}
            elif action == "close":
                _require_fields(body, common)
                self._retire(pane)
                return {"closed": True}
            else:
                raise CmdError(404, "NOT_FOUND")
            pane.next_seq += 1
            return {**result, "next_seq": pane.next_seq}

    def shutdown(self) -> None:
        with self._gate:
            self._stopped = True
            for pane in list(self._active.values()):
                with suppress(OSError, subprocess.SubprocessError, CmdError):
                    self._retire(pane)
            self._retired.clear()
            if self._active:
                raise CmdError(503, "CLEANUP_INCOMPLETE")
