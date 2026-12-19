# SPDX-License-Identifier: Apache-2.0
"""Local, owner-managed workspace and bounded deployment measurements."""
from contextlib import contextmanager
from hashlib import sha256
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import stat

from . import fs_safety

PACKAGE = Path(__file__).resolve().parent
STAMP = ".deploy-version.json"
ASSETS = ("pwos_cmd.html", "pwos_cmd.js", "pwos_cmd.css")
VENDOR = ("xterm.js", "xterm.css")


def digest(data):
    return sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def strict_object(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate field")
        return obj

    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if type(obj) is not dict:
        raise ValueError("expected object")
    canonical(obj)  # Reject non-finite numbers too.
    return obj


def checked(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or fs_safety.is_cloud_offline_file(path)):
        raise ValueError("linked or offline")
    return info


def reserved(part):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def confined(root, name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("invalid path")
    cursor = root
    for part in name.split("/"):
        if part in ("", ".", "..") or part[-1] in ". " or reserved(part):
            raise ValueError("invalid component")
        cursor /= part
        try:
            checked(cursor)
        except FileNotFoundError:
            pass
    return fs_safety.assert_path_confined_no_symlink(root, cursor)


def paths(root, config):
    dirs = {k: confined(root, v) for k, v in config["roots"].items()}
    dirs["state"] = confined(root, config["state_dir"])
    for name, path in dirs.items():
        if any(k != name and path.is_relative_to(other) for k, other in dirs.items()):
            raise ValueError("overlapping directories")
    return dirs


def bounded_read(path, cap, *, installed=False):
    info = checked(path)
    # Wheel installers may hardlink files from a package cache. Never extend
    # that allowance to user sources, the state directory or vendor files.
    if not stat.S_ISREG(info.st_mode) or (not installed and info.st_nlink != 1) or info.st_size > cap:
        raise ValueError("unsafe file or byte limit")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if os.name == "posix":
        flags |= os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("file changed")
        data = stream.read(cap + 1)
    if len(data) > cap or len(data) != info.st_size:
        raise ValueError("size changed")
    return data


@contextmanager
def ownership(state):
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = checked(state)
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise PermissionError("private directory required")
    lock = confined(state, ".lock")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(lock, flags, 0o600), "r+b") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("invalid lock")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def read_assets(root, config):
    assets = {name: bounded_read(PACKAGE / "assets" / name, 65535 if name.endswith(".html")
                                 else 1048576, installed=True) for name in ASSETS}
    for name, expected in config["vendor"].items():
        data = bounded_read(confined(root, "web/vendor/" + name), 4194304)
        if digest(data) != expected:
            raise ValueError("vendor digest mismatch")
        assets[name] = data
    return assets


def _source_head():
    """Consult only a source checkout. No lookup in an unrelated workspace."""
    if PACKAGE.parent.name != "src":
        return None
    git = PACKAGE.parent.parent / ".git"
    try:
        info = checked(git)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("external git directory")
    head = bounded_read(git / "HEAD", 4096).decode("ascii").strip()
    if head.startswith("ref: refs/heads/"):
        ref = head[5:]
        try:
            head = bounded_read(confined(git, ref), 4096).decode("ascii").strip()
        except FileNotFoundError:
            packed = bounded_read(git / "packed-refs", 1048576)
            matches = [line.split(b" ", 1)[0] for line in packed.splitlines()
                       if line.partition(b" ")[2] == ref.encode("ascii")]
            if len(matches) != 1:
                raise ValueError("unresolved head")
            head = matches[0].decode("ascii")
    if not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", head):
        raise ValueError("invalid head")
    return head


def measure(assets):
    files = [*PACKAGE.glob("*.py"), *(PACKAGE / "class_flow").glob("*.py"),
             PACKAGE / "resources/config/pwos_cmd.example.json"]
    manifest = {p.relative_to(PACKAGE).as_posix(): digest(bounded_read(p, 1048576, installed=True))
                for p in files}
    required = {"pwos_cmd.py", "_echo_worker.py", "class_flow/__init__.py",
                "class_flow/orchestrator.py", "class_flow/component.py", "class_flow/context.py",
                "class_flow/loggable.py", "class_flow/shared_state.py"}
    if not required <= manifest.keys():
        raise ValueError("incomplete installation")
    manifest.update({"assets/" + name: digest(raw) for name, raw in assets.items()})
    sentinel = "pwos_cmd.py"
    return {"schema": "pwos-cmd-deploy-version-v1", "schema_version": 1,
            "git_head": _source_head(), "sentinel": sentinel, "sentinel_sha256": manifest[sentinel],
            "revision": digest(canonical(manifest))}


def version(state, loaded):
    deployed = None
    head = None
    try:
        data = strict_object(bounded_read(state / STAMP, 4096))
        if (data.keys() != loaded.keys() or type(data["schema_version"]) is not int
                or any(data[k] != loaded[k] for k in ("schema", "schema_version", "sentinel"))
                or data["git_head"] is not None and (type(data["git_head"]) is not str
                    or not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", data["git_head"]))
                or not all(isinstance(data[k], str) and re.fullmatch("[a-f0-9]{64}", data[k])
                           for k in ("revision", "sentinel_sha256"))):
            raise ValueError("invalid stamp")
        deployed = data["revision"]
        try:
            head = _source_head()
            live = digest(bounded_read(PACKAGE / loaded["sentinel"], 1048576, installed=True))
        except (ValueError, OSError):
            status = "unverified"
        else:
            match = data == loaded and live == loaded["sentinel_sha256"] and head == loaded["git_head"]
            status = "verified" if match else "mismatch"
    except FileNotFoundError:
        status = "absent"
    except (ValueError, RecursionError):
        status = "invalid"
    except OSError:
        status = "unverified"
    return {"schema": "pwos-cmd-version-v1", "schema_version": 1, "stamp_status": status,
            "running_revision": loaded["revision"], "deployed_revision": deployed, "git_head": head,
            "deploy_stamp_ok": status == "verified", "restart_required": status != "verified"}


def initialize_state(config, root=None, *, restamp=False):
    root = Path(root or Path.cwd()).resolve()
    state = paths(root, config)["state"]
    measured = measure(read_assets(root, config))
    with ownership(state):
        target = confined(state, STAMP)
        report = version(state, measured)
        if report["deploy_stamp_ok"]:
            return report
        if report["stamp_status"] != "absent" and not restamp:
            raise ValueError("explicit restamp required")
        fs_safety.atomic_write_bytes(target, canonical(measured) + b"\n")
        report = version(state, measured)
        if not report["deploy_stamp_ok"]:
            raise ValueError("readback failed")
        return report
