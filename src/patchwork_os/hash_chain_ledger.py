# SPDX-License-Identifier: Apache-2.0
"""Single source of truth for SHA-256 hash-chained, append-only JSONL ledgers.

Used by the cockpit mailbox (``bus.jsonl``), the cockpit decision chain, and the
decision CMD ledgers (``decisions.jsonl``).  One row per line::

    {...record, "utc": "YYYY-MM-DDTHH:MM:SSZ", "prev_sha256": <hex64>, "sha256": <hex64>}

* Genesis ``prev_sha256`` is ``"0" * 64``.
* ``sha256 = SHA-256(canonical(row without "sha256"))`` where ``canonical`` is
  ``json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)``
  encoded as UTF-8.  Each line on disk is the canonical form of the full row.
* Records may not carry the reserved keys (``LEDGER_RESERVED_KEY``).
* There is no update and no delete.  A torn, newline-less tail (crash mid-write) is
  moved to a ``.quarantine-*`` file and replaced by a chained ``ledger_repair`` row; any
  other corruption fails closed with ``LEDGER_INVALID_AT_<offset>``.
* Writes are serialized by a cross-process lock, fsynced and read back; a mismatch
  truncates to the previous size and raises ``LEDGER_WRITE_FAILED``.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Union

GENESIS = "0" * 64
RESERVED_KEYS = frozenset({"utc", "prev_sha256", "sha256"})

Record = Mapping[str, Any]
RecordFactory = Callable[[List[Dict[str, Any]]], Record]


class LedgerError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def row_digest(row_without_sha: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(dict(row_without_sha))).hexdigest()


def utc_stamp(now: Optional[datetime] = None) -> str:
    moment = now or datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def chain_row(record: Record, prev_sha256: str, *, utc: str) -> Dict[str, Any]:
    """Build a sealed row from a caller record without touching disk."""
    clash = RESERVED_KEYS.intersection(record)
    if clash:
        raise LedgerError("LEDGER_RESERVED_KEY", ",".join(sorted(clash)))
    row = {**dict(record), "utc": utc, "prev_sha256": prev_sha256}
    row["sha256"] = row_digest(row)
    return row


def verify_rows(rows: List[Mapping[str, Any]]) -> Dict[str, Any]:
    """Verify an in-memory chain; returns ``{"ok", "rows", "error"}``."""
    prev = GENESIS
    for idx, row in enumerate(rows):
        body = {k: v for k, v in row.items() if k != "sha256"}
        if row.get("prev_sha256") != prev:
            return {"ok": False, "rows": idx, "error": f"LEDGER_CHAIN_BROKEN_ROW_{idx}"}
        if row.get("sha256") != row_digest(body):
            return {"ok": False, "rows": idx, "error": f"LEDGER_DIGEST_MISMATCH_ROW_{idx}"}
        prev = str(row["sha256"])
    return {"ok": True, "rows": len(rows), "error": None}


class _FileLock:
    """Cross-process exclusive lock: fcntl on POSIX, msvcrt on Windows, O_EXCL otherwise."""

    def __init__(self, path: Path, timeout_s: float, poll_s: float = 0.02) -> None:
        self.path = path
        self.timeout_s = timeout_s
        self.poll_s = poll_s
        self._fd: Optional[int] = None
        self._mode = ""

    def __enter__(self) -> "_FileLock":
        deadline = time.monotonic() + self.timeout_s
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        while True:
            try:
                import fcntl  # type: ignore[import-not-found]

                fd = os.open(self.path, flags, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    os.close(fd)
                    raise BlockingIOError
                self._fd, self._mode = fd, "fcntl"
                return self
            except ImportError:
                pass
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LedgerError("LEDGER_LOCK_TIMEOUT", self.path.name)
                time.sleep(self.poll_s)
                continue
            try:
                import msvcrt  # type: ignore[import-not-found]

                fd = os.open(self.path, flags, 0o600)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                except OSError:
                    os.close(fd)
                    if time.monotonic() >= deadline:
                        raise LedgerError("LEDGER_LOCK_TIMEOUT", self.path.name)
                    time.sleep(self.poll_s)
                    continue
                self._fd, self._mode = fd, "msvcrt"
                return self
            except ImportError:
                pass
            try:
                fd = os.open(str(self.path) + ".excl", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                self._fd, self._mode = fd, "excl"
                return self
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise LedgerError("LEDGER_LOCK_TIMEOUT", self.path.name)
                time.sleep(self.poll_s)

    def __exit__(self, *exc: Any) -> None:
        if self._fd is None:
            return
        if self._mode == "msvcrt":
            import msvcrt  # type: ignore[import-not-found]

            try:
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        os.close(self._fd)
        if self._mode == "excl":
            try:
                os.unlink(str(self.path) + ".excl")
            except OSError:
                pass
        self._fd = None


class HashChainLedger:
    """Append-only hash-chained JSONL ledger bound to one file path."""

    def __init__(self, path: Union[str, Path], *, lock_timeout_s: float = 3.0,
                 clock: Optional[Callable[[], datetime]] = None) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.lock_timeout_s = lock_timeout_s
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # -- reading ---------------------------------------------------------
    def _scan(self, raw: bytes, *, strict: bool = False) -> tuple[List[Dict[str, Any]], int, Optional[bytes]]:
        """Return (rows, good_offset, torn_tail) or raise LEDGER_INVALID_AT_<offset>."""
        rows: List[Dict[str, Any]] = []
        prev = GENESIS
        offset = 0
        while offset < len(raw):
            nl = raw.find(b"\n", offset)
            if nl < 0:
                tail = raw[offset:]
                if tail.lstrip().startswith(b"{"):
                    return rows, offset, tail
                raise LedgerError(f"LEDGER_INVALID_AT_{offset}")
            line = raw[offset:nl]
            try:
                row = json.loads(line.decode("utf-8"))
                if strict and canonical_bytes(row) != line:
                    raise LedgerError(f"LEDGER_INVALID_AT_{offset}")
            except (ValueError, RecursionError):
                raise LedgerError(f"LEDGER_INVALID_AT_{offset}") from None
            if not isinstance(row, dict):
                raise LedgerError(f"LEDGER_INVALID_AT_{offset}")
            body = {k: v for k, v in row.items() if k != "sha256"}
            if row.get("prev_sha256") != prev or row.get("sha256") != row_digest(body):
                raise LedgerError(f"LEDGER_INVALID_AT_{offset}")
            rows.append(row)
            prev = str(row["sha256"])
            offset = nl + 1
        return rows, offset, None

    def rows(self, *, strict: bool = False) -> List[Dict[str, Any]]:
        """Read one snapshot. Strict readers refuse noncanonical bytes and torn tails."""
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return []
        rows, _, tail = self._scan(raw, strict=strict)
        if strict and tail is not None:
            raise LedgerError("LEDGER_TORN_TAIL")
        return rows

    def verify(self, *, strict: bool = False) -> Dict[str, Any]:
        try:
            if not self.path.exists():
                return {"ok": True, "rows": 0, "error": None, "torn_tail": False}
            rows, _, tail = self._scan(self.path.read_bytes(), strict=strict)
        except LedgerError as exc:
            return {"ok": False, "rows": 0, "error": exc.code, "torn_tail": False}
        return {"ok": tail is None, "rows": len(rows), "error": None if tail is None else "LEDGER_TORN_TAIL",
                "torn_tail": tail is not None}

    # -- writing ---------------------------------------------------------
    def _write_and_readback(self, fd: int, start: int, payload: bytes) -> None:
        os.lseek(fd, 0, os.SEEK_END)
        written = os.write(fd, payload)
        os.fsync(fd)
        os.lseek(fd, start, os.SEEK_SET)
        echoed = os.read(fd, len(payload))
        if written != len(payload) or echoed != payload:
            os.ftruncate(fd, start)
            os.fsync(fd)
            raise LedgerError("LEDGER_WRITE_FAILED", "read-back mismatch")

    def append(self, record: Union[Record, RecordFactory], *,
               existing: Optional[Callable[[List[Dict[str, Any]]], Optional[Dict[str, Any]]]] = None) -> Dict[str, Any]:
        """Append one record (or ``record(rows)``) under the lock; ``existing(rows)`` enables idempotency."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _FileLock(self.lock_path, self.lock_timeout_s):
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
            fd = os.open(self.path, flags, 0o600)
            try:
                size = os.lseek(fd, 0, os.SEEK_END)
                os.lseek(fd, 0, os.SEEK_SET)
                raw = b""
                while len(raw) < size:
                    chunk = os.read(fd, size - len(raw))
                    if not chunk:
                        break
                    raw += chunk
                rows, good, tail = self._scan(raw)
                if tail is not None:
                    digest = hashlib.sha256(tail).hexdigest()
                    quarantine = self.path.with_name(f"{self.path.name}.quarantine-{digest[:12]}")
                    quarantine.write_bytes(tail)
                    os.ftruncate(fd, good)
                    os.fsync(fd)
                    prev = rows[-1]["sha256"] if rows else GENESIS
                    repair = chain_row({"kind": "ledger_repair", "dropped_bytes": len(tail),
                                        "dropped_sha256": digest, "quarantine": quarantine.name},
                                       prev, utc=utc_stamp(self._clock()))
                    self._write_and_readback(fd, good, canonical_bytes(repair) + b"\n")
                    rows.append(repair)
                    good += len(canonical_bytes(repair)) + 1
                if existing is not None:
                    prior = existing(rows)
                    if prior is not None:
                        return dict(prior)
                rec = record(rows) if callable(record) else record
                prev = rows[-1]["sha256"] if rows else GENESIS
                row = chain_row(rec, prev, utc=utc_stamp(self._clock()))
                self._write_and_readback(fd, good, canonical_bytes(row) + b"\n")
                return row
            finally:
                os.close(fd)


def selftest(directory: Union[str, Path]) -> Dict[str, Any]:
    """Append, verify, tamper and re-verify a scratch ledger; returns an observation dict."""
    path = Path(directory) / "selftest.jsonl"
    ledger = HashChainLedger(path)
    for idx in range(3):
        ledger.append({"kind": "selftest", "seq": idx + 1})
    clean = ledger.verify()
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b'"seq":2', b'"seq":9', 1))
    tampered = ledger.verify()
    return {"clean_ok": clean["ok"], "clean_rows": clean["rows"], "tamper_detected": not tampered["ok"]}


if __name__ == "__main__":
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as scratch:
        observed = selftest(scratch)
    print(json.dumps(observed, sort_keys=True))
    sys.exit(0 if observed["clean_ok"] and observed["tamper_detected"] else 1)
