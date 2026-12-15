#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Clean-room single-entry loopback Cockpit launcher with singleton PID/host guard and duplicate port audit.

Implements config precedence: config-json < input-json < --set key=value overrides.
Stdlib-only, shell=False, explicit CREATE_NO_WINDOW on Windows.
Never terminates operator or agent tmux sessions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import socket
import subprocess
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

DEFAULT_LOCKED = frozenset({"schema_version", "kind", "security_locked_keys", "allowed_hosts"})
BOOL_OPTS = frozenset({"open_browser", "auto_start_server", "auto_start_tunnel"})
INT_OPTS = frozenset({"port", "timeout_s"})
STR_OPTS = frozenset({
    "host", "ssh_target", "remote_hostname_casefold",
    "serve_dir", "serve_config", "serve_python", "serve_module", "state_dir",
})
ALLOWED_OPTS = BOOL_OPTS | INT_OPTS | STR_OPTS
SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._/@:-]{1,128}$")
SSH_VALUE_OPTS = frozenset({
    "-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i",
    "-J", "-L", "-l", "-m", "-O", "-o", "-P", "-p", "-Q", "-R", "-S", "-W", "-w",
})
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class CockpitEntryError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _parse_override(key: str, raw: str, locked: frozenset[str]) -> Any:
    top = key.split(".", 1)[0]
    if top in locked:
        raise CockpitEntryError("SECURITY_LOCKED_KEY_REFUSED", top)
    if key not in ALLOWED_OPTS:
        raise CockpitEntryError("OPTION_INVALID", key)
    val = raw.strip()
    if key in BOOL_OPTS:
        if val == "true":
            return True
        if val == "false":
            return False
        raise CockpitEntryError("OPTION_INVALID", f"{key} requires true or false")
    if key in INT_OPTS:
        if not val.isdigit():
            raise CockpitEntryError("OPTION_INVALID", f"{key} requires positive integer")
        return int(val)
    return val


def load_effective_options(
    config_path: Path,
    *,
    input_path: Path | None = None,
    overrides: Sequence[str] = (),
) -> tuple[dict[str, Any], str]:
    raw_bytes = config_path.read_bytes()
    cfg_sha = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()
    doc = json.loads(raw_bytes.decode("utf-8-sig"))
    if not isinstance(doc, dict) or doc.get("kind") != "pwos-cockpit-entry-config":
        raise CockpitEntryError("CONFIG_INVALID", "unexpected config kind")
    if doc.get("schema_version") != 1:
        raise CockpitEntryError("CONFIG_INVALID", "unsupported schema_version")
    raw_locked = doc.get("security_locked_keys")
    if not isinstance(raw_locked, list) or not all(isinstance(k, str) and k.strip() for k in raw_locked):
        raise CockpitEntryError("CONFIG_INVALID", "invalid security_locked_keys")
    locked = frozenset(raw_locked) | DEFAULT_LOCKED
    allowed_hosts = doc.get("allowed_hosts")
    if not isinstance(allowed_hosts, list) or not allowed_hosts:
        raise CockpitEntryError("CONFIG_INVALID", "invalid allowed_hosts")
    defaults = doc.get("defaults")
    if not isinstance(defaults, dict):
        raise CockpitEntryError("CONFIG_INVALID", "defaults must be an object")

    opts: dict[str, Any] = dict(defaults)
    if input_path is not None:
        inp = json.loads(input_path.read_text(encoding="utf-8-sig"))
        if not isinstance(inp, dict):
            raise CockpitEntryError("OPTION_INVALID", "input JSON must be an object")
        for k, v in inp.items():
            top = str(k).split(".", 1)[0]
            if top in locked:
                raise CockpitEntryError("SECURITY_LOCKED_KEY_REFUSED", top)
            if k not in ALLOWED_OPTS:
                raise CockpitEntryError("OPTION_INVALID", str(k))
            opts[k] = v

    for item in overrides:
        if "=" not in item:
            raise CockpitEntryError("OPTION_INVALID", f"expected key=value: {item!r}")
        k, v = item.split("=", 1)
        opts[k.strip()] = _parse_override(k.strip(), v, locked)

    if opts.get("host") not in allowed_hosts:
        raise CockpitEntryError("NON_LOOPBACK_REFUSED", str(opts.get("host")))
    if type(opts.get("port")) is not int or not (1024 <= opts["port"] <= 65535):
        raise CockpitEntryError("OPTION_INVALID", f"port out of range: {opts.get('port')!r}")
    if type(opts.get("timeout_s")) is not int or not (1 <= opts["timeout_s"] <= 300):
        raise CockpitEntryError("OPTION_INVALID", f"timeout_s invalid: {opts.get('timeout_s')!r}")
    for k in BOOL_OPTS:
        if type(opts.get(k)) is not bool:
            raise CockpitEntryError("OPTION_INVALID", f"{k} must be boolean")
    for k in STR_OPTS:
        val = opts.get(k)
        if not isinstance(val, str) or not SAFE_TOKEN_RE.fullmatch(val):
            raise CockpitEntryError("OPTION_INVALID", f"unsafe string token for {k}")
    return opts, cfg_sha


def detect_environment(
    remote_hostname_casefold: str,
    *,
    hostname: str | None = None,
    os_name: str | None = None,
    is_ssh_session: bool | None = None,
) -> dict[str, Any]:
    host_name = (hostname if hostname is not None else platform.node()).strip()
    sys_name = (os_name if os_name is not None else ("windows" if os.name == "nt" else platform.system().lower())).lower()
    ssh_flag = bool(os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_CLIENT")) if is_ssh_session is None else bool(is_ssh_session)
    is_target = host_name.casefold() == remote_hostname_casefold.casefold()
    route = ("target_over_ssh" if ssh_flag else "local_target") if is_target else "remote_ssh_tunnel"
    return {
        "hostname": host_name,
        "shell_env": sys_name,
        "is_target_host": is_target,
        "is_ssh_session": ssh_flag,
        "route": route,
    }


def service_identity_sha256(host: str, port: int, state_dir: Path) -> str:
    payload = f"pwos-cockpit:{host}:{int(port)}:{state_dir.resolve().as_posix()}"
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_server_cmdline(cmdline: str, port: int, serve_module: str = "patchwork_os.cockpit_server") -> bool:
    """Return True ONLY for the configured cockpit serve command bound to --port <port>."""
    try:
        tokens = shlex.split(cmdline)
    except ValueError:
        tokens = cmdline.split()
    if serve_module not in tokens or "serve" not in tokens:
        return False
    ps = str(int(port))
    for idx, tok in enumerate(tokens):
        if tok == "--port" and idx + 1 < len(tokens) and tokens[idx + 1] == ps:
            return True
        if tok == f"--port={ps}":
            return True
    return False


def is_tunnel_cmdline(
    cmdline: str,
    host: str,
    port: int,
    ssh_target: str,
    extra_targets: Sequence[str] = (),
) -> bool:
    """Return True ONLY for non-interactive -N -L <host>:<port>:127.0.0.1:<port> SSH tunnels."""
    try:
        raw_tokens = shlex.split(cmdline, posix=False)
    except ValueError:
        raw_tokens = cmdline.split()
    tokens = [t.strip('"').strip("'") for t in raw_tokens if t.strip('"').strip("'")]
    if not tokens:
        return False
    exe = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    if exe not in ("ssh", "ssh.exe"):
        return False

    forward_specs = {
        f"{host}:{int(port)}:127.0.0.1:{int(port)}",
        f"{host}:{int(port)}:localhost:{int(port)}",
    }
    has_forward = False
    has_no_cmd = False
    positional: list[str] = []
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            positional.extend(tokens[idx + 1:])
            break
        if tok == "-L" and idx + 1 < len(tokens):
            if tokens[idx + 1] in forward_specs:
                has_forward = True
            idx += 2
            continue
        if tok.startswith("-L") and tok[2:] in forward_specs:
            has_forward = True
            idx += 1
            continue
        if tok in SSH_VALUE_OPTS and idx + 1 < len(tokens):
            idx += 2
            continue
        if tok.startswith("-") and len(tok) >= 2:
            flags = tok[1:]
            if flags.isalpha() and "N" in flags:
                has_no_cmd = True
            idx += 1
            continue
        positional.append(tok)
        idx += 1

    if not (has_forward and has_no_cmd):
        return False
    allowed = {t.lower() for t in (ssh_target, *extra_targets) if t}
    if not allowed:
        return True
    if not positional:
        return False
    dest = positional[0].lower()
    return dest in allowed or dest.rsplit("@", 1)[-1] in allowed


def audit_singleton_and_port(
    *,
    host: str,
    port: int,
    state_dir: Path,
    listeners: Sequence[Mapping[str, Any]],
    lock_record: Mapping[str, Any] | None = None,
    serve_module: str = "patchwork_os.cockpit_server",
) -> dict[str, Any]:
    """Deterministic duplicate-port and singleton ownership audit."""
    resolved_hosts = {host, "127.0.0.1"} if host == "localhost" else {host}
    matching = [row for row in listeners if row.get("host") in resolved_hosts and int(row.get("port", -1)) == int(port)]
    expected_id = service_identity_sha256(host, port, state_dir)

    if len(matching) == 0:
        return {
            "status": "clear",
            "reusable": False,
            "service_identity_sha256": expected_id,
            "listener_count": 0,
        }
    if len(matching) > 1:
        raise CockpitEntryError(
            "DUPLICATE_PORT_LISTENERS",
            f"{len(matching)} listeners bound to {host}:{port}",
        )

    only = matching[0]
    cmd = str(only.get("cmdline") or "")
    pid = only.get("pid")
    lock_pid = lock_record.get("pid") if isinstance(lock_record, Mapping) else None
    lock_id = lock_record.get("service_identity_sha256") if isinstance(lock_record, Mapping) else None
    cmd_matches = is_server_cmdline(cmd, port, serve_module=serve_module)
    owned = cmd_matches and (lock_pid is None or lock_pid == pid) and (lock_id in (None, expected_id))

    if not owned:
        raise CockpitEntryError(
            "PORT_HELD_BY_FOREIGN_SERVICE",
            f"pid={pid} on {host}:{port} does not prove ownership for {state_dir.as_posix()}",
        )
    return {
        "status": "owned_running",
        "reusable": True,
        "pid": pid,
        "service_identity_sha256": expected_id,
        "listener_count": 1,
    }


def probe_health(host: str, port: int, timeout: float = 1.5) -> dict[str, Any] | None:
    url = f"http://{host}:{int(port)}/api/health"
    req = urllib.request.Request(url, headers={"Host": f"{host}:{int(port)}"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("status") == "ok":
                    return data
    except Exception:
        return None
    return None


def is_tcp_listening(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos-cockpit-entry", description="Clean-room single-entry Cockpit launcher skeleton.")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--input", dest="input_path", type=Path, default=None)
    parser.add_argument("--set", dest="overrides", action="append", default=[])
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--shutdown", action="store_true")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--tunnel-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    modes = [m for m, on in (("--status", args.status), ("--shutdown", args.shutdown), ("--restart", args.restart)) if on]
    if len(modes) > 1 or (args.tunnel_only and not args.shutdown):
        print(json.dumps({"ok": False, "code": "OPTION_INVALID", "detail": "invalid lifecycle flag combination"}))
        return 2
    try:
        opts, cfg_sha = load_effective_options(args.config, input_path=args.input_path, overrides=args.overrides)
    except (CockpitEntryError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "code": getattr(exc, "code", "CONFIG_INVALID"), "detail": str(exc)}))
        return 2

    env_info = detect_environment(opts["remote_hostname_casefold"])
    action = "status" if args.status else ("shutdown" if args.shutdown else ("restart" if args.restart else "start"))
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    base_url = f"http://{opts['host']}:{opts['port']}/"

    if args.dry_run:
        print(json.dumps({
            "ok": True,
            "mode": "dry_run",
            "action": action,
            "tunnel_only": bool(args.tunnel_only),
            "checked_at": ts,
            "config_sha256": cfg_sha,
            "environment": env_info,
            "base_url": base_url,
            "will_open_browser": bool(action in ("start", "restart") and opts["open_browser"] and not args.no_browser),
            "auto_start_server": bool(opts["auto_start_server"]),
            "auto_start_tunnel": bool(opts["auto_start_tunnel"] and not env_info["is_target_host"]),
        }, indent=2))
        return 0

    if args.status:
        health = probe_health(opts["host"], int(opts["port"]))
        print(json.dumps({
            "ok": health is not None,
            "mode": "status",
            "checked_at": ts,
            "config_sha256": cfg_sha,
            "environment": env_info,
            "base_url": base_url,
            "health": health,
        }, indent=2))
        return 0 if health is not None else 1

    print(json.dumps({
        "ok": False,
        "code": "EXECUTION_NOT_BOUND_IN_SKELETON",
        "detail": "Use --dry-run or --status in the clean-room reference skeleton; bind host transport before live start/shutdown.",
    }))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
