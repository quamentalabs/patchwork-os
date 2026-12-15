# SPDX-License-Identifier: Apache-2.0
"""Clean-room filesystem, hook-schema, and hygiene safety guards for Patchwork-OS.

Implements deterministic Tier-0 runtime safety primitives (stdlib-only):
  1. Same-directory atomic writes (`NamedTemporaryFile` + `fsync` + `os.replace`)
     for SMB/CIFS and local filesystem durability without trailing-byte corruption.
  2. Cloud-on-demand offline attribute inspection (`FILE_ATTRIBUTE_OFFLINE |
     FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS`) so
     read-only probes never accidentally hydrate cloud-only stubs on Windows.
  3. Symlink and junction path-confinement validation (`STATE_PATH_LINKED`,
     `STATE_PATH_ESCAPE`) before reading or writing state files.
  4. Singular and plural subagent hook payload normalization with fail-closed
     rejection of mixed-schema smuggling payloads.
  5. External-rule clean-room repository scanner (`audit_cleanroom_tree`).
"""
from __future__ import annotations

import ctypes
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

WIN_ATTR_OFFLINE = 0x1000
WIN_ATTR_RECALL_ON_OPEN = 0x40000
WIN_ATTR_RECALL_ON_DATA_ACCESS = 0x400000
WIN_CLOUD_OFFLINE_MASK = WIN_ATTR_OFFLINE | WIN_ATTR_RECALL_ON_OPEN | WIN_ATTR_RECALL_ON_DATA_ACCESS

SINGULAR_SUBAGENT_KEYS = frozenset({"TypeName", "Role", "Prompt", "Model"})
PLURAL_SUBAGENT_KEY = "Subagents"


class SafetyError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Atomically write bytes via a same-directory temp file, fsync, and os.replace."""
    dest = Path(target)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(dest.parent),
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def atomic_write_text(target: Path, text: str, encoding: str = "utf-8") -> None:
    atomic_write_bytes(target, text.encode(encoding))


def get_windows_file_attributes(path: Path) -> int | None:
    """Return Win32 attribute bitmask on Windows, or None on non-Windows platforms."""
    if os.name != "nt":
        return None
    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
    if attrs == 0xFFFFFFFF:
        return None
    return int(attrs)


def is_cloud_offline_file(path: Path, *, attr_mask: int | None = None) -> bool:
    """Return True when file attributes indicate a cloud-only/unhydrated placeholder."""
    mask = get_windows_file_attributes(path) if attr_mask is None else int(attr_mask)
    if mask is None:
        return False
    return bool(mask & WIN_CLOUD_OFFLINE_MASK)


def safe_read_local_bytes(path: Path, *, attr_mask: int | None = None) -> bytes:
    """Refuse to hydrate cloud-only files before invoking read_bytes()."""
    p = Path(path)
    if not p.is_file():
        raise SafetyError("FILE_ABSENT", p.as_posix())
    if is_cloud_offline_file(p, attr_mask=attr_mask):
        raise SafetyError("CLOUD_OFFLINE_FILE_REFUSED", p.as_posix())
    return p.read_bytes()


def assert_path_confined_no_symlink(root: Path, candidate: Path) -> Path:
    """Ensure candidate stays inside root with zero symlink or junction segments."""
    base = Path(root).resolve()
    raw = Path(candidate)
    if not raw.is_absolute():
        raw = base / raw
    if ".." in raw.parts:
        raise SafetyError("STATE_PATH_ESCAPE", raw.as_posix())

    try:
        rel_parts = raw.relative_to(base).parts
    except ValueError:
        try:
            rel_parts = raw.relative_to(Path(root)).parts
        except ValueError as exc:
            raise SafetyError("STATE_PATH_ESCAPE", raw.as_posix()) from exc

    cur = base
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction()):
            raise SafetyError("STATE_PATH_LINKED", cur.as_posix())

    resolved = raw.resolve()
    if not resolved.is_relative_to(base):
        raise SafetyError("STATE_PATH_ESCAPE", resolved.as_posix())
    return resolved


def normalize_subagent_hook_payload(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Accept either plural `Subagents` list OR singular `{TypeName, Role, Prompt, Model}` object.

    Refuses mixed plural+singular smuggling payloads fail-closed (`MIXED_SCHEMA_SMUGGLING_REFUSED`).
    """
    if not isinstance(payload, Mapping):
        raise SafetyError("INVALID_PAYLOAD", "payload must be a mapping")
    has_plural = PLURAL_SUBAGENT_KEY in payload
    present_singular = SINGULAR_SUBAGENT_KEYS.intersection(payload.keys())
    if has_plural and present_singular:
        raise SafetyError("MIXED_SCHEMA_SMUGGLING_REFUSED", "cannot combine Subagents with singular fields")

    if has_plural:
        items = payload[PLURAL_SUBAGENT_KEY]
        if not isinstance(items, list) or not items:
            raise SafetyError("INVALID_PAYLOAD", "Subagents must be a non-empty list")
        normalized: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            if not isinstance(item, Mapping):
                raise SafetyError("INVALID_PAYLOAD", f"Subagents[{idx}] must be an object")
            normalized.append(dict(item))
        return normalized

    if present_singular:
        type_name = payload.get("TypeName")
        prompt = payload.get("Prompt")
        if not isinstance(type_name, str) or not type_name.strip():
            raise SafetyError("INVALID_PAYLOAD", "singular TypeName must be a non-empty string")
        if not isinstance(prompt, str) or not prompt.strip():
            raise SafetyError("INVALID_PAYLOAD", "singular Prompt must be a non-empty string")
        entry: dict[str, Any] = {"TypeName": type_name.strip(), "Prompt": prompt}
        for opt in ("Role", "Model"):
            if opt in payload and payload[opt] is not None:
                if not isinstance(payload[opt], str) or not payload[opt].strip():
                    raise SafetyError("INVALID_PAYLOAD", f"singular {opt} must be a non-empty string")
                entry[opt] = payload[opt].strip()
        return [entry]

    raise SafetyError("INVALID_PAYLOAD", "expected Subagents list or singular TypeName/Prompt fields")


def audit_cleanroom_tree(
    root: Path,
    rules: Sequence[Mapping[str, Any]],
    *,
    extensions: Sequence[str] = (".py", ".json", ".md", ".html", ".css", ".js", ".yml", ".yaml", ".toml"),
) -> dict[str, Any]:
    """Scan a directory tree against caller-supplied clean-room denylist regex rules."""
    compiled = [
        (str(r["id"]), re.compile(str(r["pattern"]), re.IGNORECASE if r.get("case_insensitive", True) else 0))
        for r in rules
    ]
    ext_set = {e.lower() for e in extensions}
    base = Path(root).resolve()
    findings: list[dict[str, str]] = []
    files_scanned = 0
    for path in sorted(base.rglob("*")):
        if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
            continue
        if path.suffix.lower() not in ext_set:
            continue
        files_scanned += 1
        rel = path.relative_to(base).as_posix()
        for rid, rx in compiled:
            if rx.search(rel):
                findings.append({"path": rel, "surface": "path", "rule_id": rid})
        text = path.read_bytes().decode("utf-8", errors="ignore")
        for rid, rx in compiled:
            if rx.search(text):
                findings.append({"path": rel, "surface": "body", "rule_id": rid})
    return {
        "valid": len(findings) == 0,
        "files_scanned": files_scanned,
        "finding_count": len(findings),
        "findings": findings[:50],
    }
