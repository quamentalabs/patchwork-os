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


DEFAULT_MUTATING_GIT_SUBCOMMANDS = frozenset({
    "checkout", "switch", "reset", "clean", "restore", "merge", "rebase",
    "cherry-pick", "pull", "add", "commit", "rm", "stash", "mv", "apply",
    "revert", "am",
})
DEFAULT_PROTECTED_SCRATCH_SEGMENTS = (".scratch",)
_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):/(.*)$")
_WSL_MNT_RE = re.compile(r"^/mnt/([A-Za-z])/(.*)$")


def _norm_slash_path(raw: str, *, cwd: str | None = None) -> str:
    text = raw.strip().strip("\"'").replace("\\", "/")
    if not text:
        return ""
    if text.startswith("~/"):
        text = Path.home().as_posix().rstrip("/") + text[1:]
    elif text == "~":
        text = Path.home().as_posix()
    m_wsl = _WSL_MNT_RE.match(text)
    if m_wsl:
        text = f"{m_wsl.group(1).lower()}:/{m_wsl.group(2)}"
    elif _WIN_DRIVE_RE.match(text):
        text = text[0].lower() + text[1:]
    elif not text.startswith("/"):
        base = (cwd or Path.cwd().as_posix()).replace("\\", "/").rstrip("/")
        m_bw = _WSL_MNT_RE.match(base)
        if m_bw:
            base = f"{m_bw.group(1).lower()}:/{m_bw.group(2)}"
        elif _WIN_DRIVE_RE.match(base):
            base = base[0].lower() + base[1:]
        text = f"{base}/{text}"
    prefix = ""
    rest = text
    md = _WIN_DRIVE_RE.match(text)
    if md:
        prefix = f"{md.group(1).lower()}:/"
        rest = md.group(2)
    elif text.startswith("/"):
        prefix = "/"
        rest = text[1:]
    parts: list[str] = []
    for seg in rest.split("/"):
        if not seg or seg == ".":
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    return prefix + "/".join(parts)


def _norm_to_os_path(norm: str) -> Path:
    md = _WIN_DRIVE_RE.match(norm)
    if md:
        d, rest = md.group(1), md.group(2)
        return Path(f"{d.upper()}:/{rest}") if os.name == "nt" else Path(f"/mnt/{d.lower()}/{rest}")
    return Path(norm)


def _has_scratch_segment(norm_path: str, protected_segments: Sequence[str]) -> bool:
    prot = {s.strip("/").lower() for s in protected_segments if s.strip("/")}
    return any(seg.lower() in prot for seg in norm_path.split("/") if seg)


def _is_linked_worktree_gitdir(resolved: Path) -> bool:
    parts = [p.lower() for p in resolved.parts]
    return len(parts) >= 3 and parts[-3] == ".git" and parts[-2] == "worktrees"


def _gitdir_is_safe_inside_scratch(git_entry: Path, protected_segments: Sequence[str]) -> bool:
    try:
        if git_entry.is_symlink():
            resolved = git_entry.resolve()
            if not _has_scratch_segment(_norm_slash_path(str(resolved)), protected_segments):
                return False
            return resolved.is_dir() and (resolved / "HEAD").is_file()
        if git_entry.is_dir():
            resolved = git_entry.resolve()
            if not (
                _has_scratch_segment(_norm_slash_path(str(resolved)), protected_segments)
                or _is_linked_worktree_gitdir(resolved)
            ):
                return False
            return (resolved / "HEAD").is_file()
        if git_entry.is_file():
            lines = git_entry.read_text(encoding="utf-8", errors="ignore").splitlines()
            if not lines or not lines[0].strip().lower().startswith("gitdir:"):
                return False
            raw_t = lines[0].split(":", 1)[1].strip()
            if not raw_t:
                return False
            target = Path(raw_t)
            if not target.is_absolute():
                target = git_entry.parent / target
            resolved = target.resolve()
            if not (
                _has_scratch_segment(_norm_slash_path(str(resolved)), protected_segments)
                or _is_linked_worktree_gitdir(resolved)
            ):
                return False
            return (resolved / "HEAD").is_file()
    except OSError:
        return False
    return False


def _has_safe_local_git_in_scratch(target_norm: str, protected_segments: Sequence[str]) -> bool:
    prot = {s.strip("/").lower() for s in protected_segments if s.strip("/")}
    fs_path = _norm_to_os_path(target_norm)
    try:
        cur = fs_path.resolve() if fs_path.exists() else fs_path
    except OSError:
        cur = fs_path
    while True:
        if cur.name.lower() in prot:
            return False
        g = cur / ".git"
        if g.exists() or g.is_symlink():
            return _gitdir_is_safe_inside_scratch(g, protected_segments)
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent


def _tokenize_command_segments(cmd: str) -> list[list[str]]:
    segments: list[list[str]] = []
    cur: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(cmd[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch in (";", "\n") or (ch in ("&", "|") and i + 1 < n and cmd[i + 1] == ch) or ch == "|":
            if buf:
                cur.append("".join(buf))
                buf = []
            if cur:
                segments.append(cur)
                cur = []
            i += 2 if ch in ("&", "|") and i + 1 < n and cmd[i + 1] == ch else 1
            continue
        if ch.isspace():
            if buf:
                cur.append("".join(buf))
                buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        cur.append("".join(buf))
    if cur:
        segments.append(cur)
    return segments


def _expand_shell_c_segments(segments: list[list[str]]) -> list[list[str]]:
    out: list[list[str]] = []
    shells = {"sh", "bash", "zsh", "dash"}
    for seg in segments:
        out.append(seg)
        if not seg:
            continue
        exe = Path(seg[0].replace("\\", "/")).name.lower().removesuffix(".exe")
        if exe in shells:
            for k in range(1, len(seg) - 1):
                fl = seg[k]
                if fl in ("-c", "-lc", "-cl") or (fl.startswith("-") and not fl.startswith("--") and "c" in fl[1:]):
                    out.extend(_tokenize_command_segments(seg[k + 1]))
                    break
    return out


def check_nested_scratch_git_parent_walk(
    command: str,
    *,
    cwd: str | Path | None = None,
    protected_segments: Sequence[str] = DEFAULT_PROTECTED_SCRATCH_SEGMENTS,
    mutating_subcommands: Sequence[str] | frozenset[str] = DEFAULT_MUTATING_GIT_SUBCOMMANDS,
) -> dict[str, Any]:
    """Refuse mutating git commands targeting paths under .scratch/ lacking a safe local .git/HEAD.

    Prevents uninitialized scratch subdirectories from parent-walking into the enclosing
    repository's .git directory and clobbering tracked host files.
    """
    mutating = {str(s).lower() for s in mutating_subcommands}
    running_cwd = _norm_slash_path(str(cwd or Path.cwd()))
    value_global_flags = {"--config-env", "--namespace", "--super-prefix", "--exec-path"}

    for seg in _expand_shell_c_segments(_tokenize_command_segments(command)):
        idx = 0
        env_git_dir: str | None = None
        env_work_tree: str | None = None
        while idx < len(seg):
            tok = seg[idx]
            if tok in ("env", "command", "call", "&"):
                idx += 1
                continue
            if "=" in tok and not tok.startswith("-"):
                k, _, v = tok.partition("=")
                if k == "GIT_DIR" and v:
                    env_git_dir = v
                elif k == "GIT_WORK_TREE" and v:
                    env_work_tree = v
                idx += 1
                continue
            break
        if idx >= len(seg):
            continue
        exe = Path(seg[idx].replace("\\", "/")).name.lower().removesuffix(".exe")
        if exe in ("cd", "pushd", "set-location", "sl") and idx + 1 < len(seg):
            dest = seg[idx + 1]
            if dest not in ("-", "/d", "/D"):
                running_cwd = _norm_slash_path(dest, cwd=running_cwd)
            continue
        if exe != "git":
            continue

        target_cwd = running_cwd
        explicit_git_dir = env_git_dir
        explicit_work_tree = env_work_tree
        subcmd: str | None = None
        j = idx + 1
        while j < len(seg):
            t = seg[j]
            if t == "-C" and j + 1 < len(seg):
                target_cwd = _norm_slash_path(seg[j + 1], cwd=target_cwd)
                j += 2
                continue
            if t.startswith("-C") and len(t) > 2:
                target_cwd = _norm_slash_path(t[2:], cwd=target_cwd)
                j += 1
                continue
            if t == "--git-dir" and j + 1 < len(seg):
                explicit_git_dir = seg[j + 1]
                j += 2
                continue
            if t.startswith("--git-dir="):
                explicit_git_dir = t.split("=", 1)[1]
                j += 1
                continue
            if t == "--work-tree" and j + 1 < len(seg):
                explicit_work_tree = seg[j + 1]
                j += 2
                continue
            if t.startswith("--work-tree="):
                explicit_work_tree = t.split("=", 1)[1]
                j += 1
                continue
            if t == "-c" and j + 1 < len(seg):
                j += 2
                continue
            if t in value_global_flags and j + 1 < len(seg):
                j += 2
                continue
            if t.startswith("-"):
                j += 1
                continue
            subcmd = t.lower()
            break

        if subcmd not in mutating:
            continue

        check_target = _norm_slash_path(explicit_work_tree, cwd=target_cwd) if explicit_work_tree else target_cwd
        if not _has_scratch_segment(check_target, protected_segments):
            fs_t = _norm_to_os_path(check_target)
            try:
                if fs_t.exists() or fs_t.is_symlink():
                    real_t = _norm_slash_path(str(fs_t.resolve()))
                    if _has_scratch_segment(real_t, protected_segments):
                        check_target = real_t
                    else:
                        continue
                else:
                    continue
            except OSError:
                continue

        if explicit_git_dir:
            gd_norm = _norm_slash_path(explicit_git_dir, cwd=target_cwd)
            if _gitdir_is_safe_inside_scratch(_norm_to_os_path(gd_norm), protected_segments):
                continue
            return {
                "allowed": False,
                "code": "NESTED_SCRATCH_GIT_PARENT_WALK_REFUSED",
                "subcommand": subcmd,
                "target": check_target,
                "reason": (
                    f"Mutating git {subcmd} targets scratch path {check_target!r} with unsafe "
                    f"git-dir {gd_norm!r} outside local scratch .git/HEAD."
                ),
            }

        if not _has_safe_local_git_in_scratch(check_target, protected_segments):
            return {
                "allowed": False,
                "code": "NESTED_SCRATCH_GIT_PARENT_WALK_REFUSED",
                "subcommand": subcmd,
                "target": check_target,
                "reason": (
                    f"Mutating git {subcmd} targets scratch path {check_target!r} lacking a safe "
                    "local .git/HEAD; parent-walk into enclosing repository refused."
                ),
            }

    return {"allowed": True, "code": "OK", "subcommand": None, "target": running_cwd, "reason": ""}

