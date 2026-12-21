# SPDX-License-Identifier: Apache-2.0
"""Single- and multi-machine WSL zero-context sealed-kit seat deploy planner and verifier.

This pure-stdlib subsystem builds deterministic launch plans, sealed input kits,
sanitized environment wrappers, post-run contamination/residue checks, and
orphan-zero tmux lifecycle scripts across both:

1. ``single_machine_wsl`` (host -> ``wsl.exe -e`` -> local WSL2 native Linux arena)
2. ``multi_machine_ssh_wsl`` (host -> ``ssh -o BatchMode=yes`` LF-only base64 stdin
   -> remote Linux/WSL native arena)

All flags, paths, adapter templates, and security locks come from the 3-layer
configuration contract (``config-json < input-json < --set``). No hostnames,
credentials, or model identifiers are hardcoded in source.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config
from .deploy_cli import resolve_adapter_capabilities, verify_parent_child_lease_isolation

SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_-]{0,46}[A-Za-z0-9])?$|^[A-Za-z0-9]$")
REQUIRED_LOCKED = frozenset({
    "forbid_parent_repo_access",
    "forbid_ambient_env_bleed",
    "require_preimage_answer_edit",
    "require_kit_sha256_manifest",
    "require_orphan_zero_closeout",
    "allow_self_validation",
    "forbid_bypass_on_readonly_kit",
    "forbid_drvfs_active_kit",
    "allowed_topologies",
    "protected_tmux_globs",
})


class IsolatedSeatRefusal(ValueError):
    """Fail-closed refusal with stable machine code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def validate_safe_id(value: str, label: str) -> str:
    if not isinstance(value, str) or SAFE_TOKEN_RE.fullmatch(value) is None or "--" in value:
        raise IsolatedSeatRefusal(
            "INVALID_SEAT_IDENTIFIER",
            f"{label} must match [A-Za-z0-9_-] without '.', ':', or '--', got {value!r}",
        )
    return value


def validate_posix_arena(
    arena_path: str,
    *,
    forbid_drvfs: bool,
    drvfs_prefix_regex: str = "",
) -> str:
    if not isinstance(arena_path, str) or not arena_path.startswith("/"):
        raise IsolatedSeatRefusal("ARENA_PATH_INVALID", f"arena must be absolute POSIX path: {arena_path!r}")
    if ".." in arena_path.split("/") or any(c in arena_path for c in ("\r", "\n", "\x00", ";", "|", "&", "`", "$")):
        raise IsolatedSeatRefusal("ARENA_PATH_UNSAFE", arena_path)
    norm = posixpath.normpath(arena_path)
    if norm == "/":
        raise IsolatedSeatRefusal("ARENA_PATH_INVALID", "root '/' is forbidden as arena")
    if forbid_drvfs and drvfs_prefix_regex and re.match(drvfs_prefix_regex, norm):
        raise IsolatedSeatRefusal(
            "DRVFS_ACTIVE_KIT_FORBIDDEN",
            f"active isolated-seat kits must live on native Linux ext4/tmp, not DrvFS {norm!r}",
        )
    return norm


def load_config(
    config_json: str | Path | Mapping[str, Any] | None,
    input_json: str | Path | Mapping[str, Any] | None = None,
    set_pairs: Sequence[str] | None = None,
) -> dict[str, Any]:
    if config_json is None:
        raise IsolatedSeatRefusal("CONFIG_REQUIRED", "--config-json is mandatory")
    cfg = resolve_locked_config(
        config_json,
        input_json,
        set_pairs,
        expected_kind="pwos-isolated-seat-config",
    )
    locked = set(cfg.get("security_locked_keys") or ())
    missing = sorted(REQUIRED_LOCKED - locked)
    if missing:
        raise IsolatedSeatRefusal("SECURITY_LOCK_INCOMPLETE", ",".join(missing))
    if cfg.get("topology") not in set(cfg.get("allowed_topologies") or ()):
        raise IsolatedSeatRefusal("TOPOLOGY_UNSUPPORTED", str(cfg.get("topology")))
    if cfg.get("forbid_parent_repo_access") is not True or cfg.get("require_preimage_answer_edit") is not True:
        raise IsolatedSeatRefusal("ISOLATION_INVARIANT_DISABLED", "hard isolation flags must remain true")
    return cfg


def build_sanitized_env_prefix(cfg: Mapping[str, Any], *, isolated_home: str | None = None) -> list[str]:
    """Build portable POSIX `env -u ...` argv prefix stripping ambient proxy/harness vars."""
    argv = ["env"]
    for var in cfg.get("env_strip_vars") or ():
        name = str(var).strip()
        if not name or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise IsolatedSeatRefusal("ENV_VAR_NAME_INVALID", repr(var))
        argv.extend(["-u", name])
    if isolated_home:
        argv.append(f"HOME={isolated_home}")
    argv.append("LC_ALL=C.UTF-8")
    return argv


def build_sealed_kit(
    *,
    kit_dir: Path,
    charge_text: str,
    input_files: Sequence[Path],
    result_filename: str = "task_result.md",
    preimage_text: str = "# Seat Answer Template\n\nREPLACE_WITH_VERIFIED_FINDINGS\n",
    cfg: Mapping[str, Any],
) -> dict[str, Any]:
    """Materialize a 0700 zero-context sealed kit copying all declared inputs directly inside kit_dir.

    Prevents `context-outside-seat-cwd` (parent-relative or symlinked files outside cwd)
    and fails closed if forbidden markers (`.git`, keys, `.env`) or path escapes occur.
    """
    if not charge_text.strip():
        raise IsolatedSeatRefusal("CHARGE_EMPTY", "charge_text must be non-empty")
    if "/" in result_filename or "\\" in result_filename or result_filename in {".", ".."}:
        raise IsolatedSeatRefusal("KIT_PATH_ESCAPE", result_filename)

    forbidden = {str(x).lower() for x in (cfg.get("forbidden_kit_names") or ())}
    max_bytes = int(cfg.get("max_kit_bytes", 4194304))

    kit_root = kit_dir.resolve()
    kit_root.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(kit_root, 0o700)

    inputs_dir = kit_root / "inputs"
    inputs_dir.mkdir(exist_ok=True)

    entries: list[dict[str, Any]] = []
    total_bytes = 0

    def _record(rel: str, data: bytes, role: str) -> None:
        nonlocal total_bytes
        total_bytes += len(data)
        if total_bytes > max_bytes:
            raise IsolatedSeatRefusal("KIT_OVER_BUDGET", f"{total_bytes} > {max_bytes}")
        entries.append({"path": rel, "role": role, "bytes": len(data), "sha256": _sha256_bytes(data)})

    charge_path = kit_root / "charge.md"
    charge_bytes = charge_text.replace("\r\n", "\n").encode("utf-8")
    charge_path.write_bytes(charge_bytes)
    _record("charge.md", charge_bytes, "charge")

    preimage_path = kit_root / result_filename
    preimage_bytes = preimage_text.replace("\r\n", "\n").encode("utf-8")
    preimage_path.write_bytes(preimage_bytes)
    preimage_sha = _sha256_bytes(preimage_bytes)
    _record(result_filename, preimage_bytes, "answer_preimage")

    seen_names: set[str] = set()
    for src in input_files:
        p = Path(src)
        if p.is_symlink():
            raise IsolatedSeatRefusal("KIT_SYMLINK_FORBIDDEN", f"refusing symlink input {p}")
        if not p.is_file():
            raise IsolatedSeatRefusal("KIT_INPUT_MISSING", str(p))
        if p.name.lower() in forbidden or any(part.lower() in forbidden for part in p.parts):
            raise IsolatedSeatRefusal("KIT_FORBIDDEN_MARKER", str(p))
        if p.name in seen_names:
            raise IsolatedSeatRefusal("KIT_DUPLICATE_INPUT", p.name)
        seen_names.add(p.name)
        dst = (inputs_dir / p.name).resolve()
        try:
            dst.relative_to(inputs_dir.resolve())
        except ValueError:
            raise IsolatedSeatRefusal("KIT_PATH_ESCAPE", str(p)) from None
        raw = p.read_bytes()
        dst.write_bytes(raw)
        if os.name != "nt":
            os.chmod(dst, stat.S_IRUSR)
        _record(f"inputs/{p.name}", raw, "readonly_input")

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "kind": "pwos-sealed-kit-manifest",
        "kit_mode": str(cfg.get("kit_mode", "readonly_audit")),
        "result_filename": result_filename,
        "answer_preimage_sha256": preimage_sha,
        "total_bytes": total_bytes,
        "files": entries,
    }
    manifest["manifest_sha256"] = _sha256_bytes(
        json.dumps(manifest, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    )
    (kit_root / "kit_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def render_seat_launch_plan(
    *,
    cfg: Mapping[str, Any],
    wave_id: str,
    seat_id: str,
    adapter_id: str,
    model_id: str,
    effort: str = "high",
    kit_mode: str | None = None,
    owner_session: str | None = None,
    parent_claimed_paths: Sequence[str] = (),
    live_catalog_models: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Produce a dry-run, deterministic launch plan for single- or multi-machine WSL isolated seats."""
    wave = validate_safe_id(wave_id, "wave_id")
    seat = validate_safe_id(seat_id, "seat_id")
    mode = str(kit_mode or cfg.get("kit_mode", "readonly_audit"))
    if mode not in {"readonly_audit", "scoped_write"}:
        raise IsolatedSeatRefusal("KIT_MODE_INVALID", mode)

    adapters = cfg.get("adapters") or {}
    if adapter_id not in adapters:
        raise IsolatedSeatRefusal("ADAPTER_UNKNOWN", adapter_id)
    spec = adapters[adapter_id]

    if owner_session:
        lease_chk = verify_parent_child_lease_isolation(
            owner_session=owner_session,
            parent_claimed_paths=parent_claimed_paths,
        )
        if not lease_chk["valid"]:
            raise IsolatedSeatRefusal("RESULT_LEASE_REFUSED", ",".join(lease_chk["violations"]))

    # Explicit live-catalog model check for multi-family adapters (e.g. kiro)
    if spec.get("require_explicit_model_from_live_catalog"):
        refused = {str(x).lower() for x in (spec.get("refused_model_aliases") or ())}
        if not model_id or model_id.strip().lower() in refused:
            raise IsolatedSeatRefusal("MODEL_EXPLICIT_REQUIRED", f"{adapter_id} refuses implicit model {model_id!r}")
        if live_catalog_models is not None and model_id not in set(live_catalog_models):
            raise IsolatedSeatRefusal("MODEL_NOT_IN_LIVE_CATALOG", model_id)

    base_argv = list(spec["readonly_argv"] if mode == "readonly_audit" else spec["scoped_write_argv"])
    if model_id:
        base_argv.extend([str(spec.get("model_flag", "--model")), model_id])
    if effort and spec.get("effort_flag"):
        base_argv.extend([str(spec["effort_flag"]), effort])

    # Fail-closed guard: never permit bypass/yolo/trust-all on read-only sealed kits
    if mode == "readonly_audit" and cfg.get("forbid_bypass_on_readonly_kit", True):
        forbidden_flags = set(cfg.get("forbidden_readonly_flags") or ())
        bad = [a for a in base_argv if a in forbidden_flags]
        if bad:
            raise IsolatedSeatRefusal("BYPASS_ON_READONLY_REFUSED", ",".join(bad))

    topology = str(cfg["topology"])
    tcfg = cfg[topology]
    arena_base = validate_posix_arena(
        str(tcfg["arena_root_posix"]),
        forbid_drvfs=bool(cfg.get("forbid_drvfs_active_kit", True)),
        drvfs_prefix_regex=str(cfg.get("drvfs_prefix_regex", "")),
    )
    session_name = f"{cfg.get('tmux_session_prefix', 'seat-')}{wave}--{seat}"
    seat_dir = posixpath.join(arena_base, wave, seat)
    env_prefix = build_sanitized_env_prefix(cfg)
    full_inner_argv = [*env_prefix, *base_argv]

    if topology == "single_machine_wsl":
        wsl_bin = str(tcfg.get("wsl_executable", "wsl.exe"))
        transport_argv = [wsl_bin]
        if tcfg.get("distro"):
            transport_argv.extend(["-d", str(tcfg["distro"])])
        transport_argv.extend(["-e", "tmux", "new-session", "-d", "-s", session_name, "-c", seat_dir])
    else:
        ssh_bin = str(tcfg.get("ssh_executable", "ssh"))
        transport_argv = [
            ssh_bin,
            "-o", f"BatchMode={'yes' if tcfg.get('batch_mode', True) else 'no'}",
            "-o", f"StrictHostKeyChecking={tcfg.get('strict_host_key_checking', 'yes')}",
            "-o", f"ConnectTimeout={int(tcfg.get('connect_timeout_seconds', 10))}",
            "-o", f"ServerAliveInterval={int(tcfg.get('server_alive_interval_seconds', 15))}",
            "-p", str(int(tcfg.get("port", 22))),
        ]
        if tcfg.get("jump_host"):
            transport_argv.extend(["-J", str(tcfg["jump_host"])])
        remote_prefix = str(cfg.get("remote_script_prefix", ".pwos_seat"))
        transport_argv.extend([
            str(tcfg["host_alias"]),
            f"base64 -di > {remote_prefix}.$$ && LC_ALL=C.UTF-8 bash {remote_prefix}.$$; rc=$?; rm -f {remote_prefix}.$$; exit $rc",
        ])

    # Zero-zombie tmux runner wrapper: remain-on-exit off, subshell RC capture, atomic meta.
    # In readonly_audit with zero-tool stdin adapters (e.g. cc --tools ""), bundle charge.md +
    # inputs/* onto stdin and atomically extract the JSON `result` field into task_result.md so
    # zero-tool isolation and ANSWER_UNEDITED_PREIMAGE proof both hold without contradiction.
    quoted_cmd = " ".join(shlex.quote(x) for x in full_inner_argv)
    if mode == "readonly_audit" and spec.get("supports_stdin_charge") and spec.get("extract_stdout_json_result_in_readonly"):
        exec_block = (
            "( { cat charge.md; "
            'for f in inputs/*; do [ -f "$f" ] && printf \'\\n=== INPUT: %s ===\\n\' "$f" && cat "$f"; done; } '
            f"| {quoted_cmd} > seat.out.txt 2> seat.err.txt )\n"
            "_rc=$?\n"
            'if [ "$_rc" -eq 0 ] && [ -s seat.out.txt ]; then\n'
            '  python3 -B -c \'import json, pathlib; raw=json.loads(pathlib.Path("seat.out.txt").read_text(encoding="utf-8")); '
            'txt=str(raw.get("result","")).strip(); '
            'txt and pathlib.Path("task_result.md.tmp").write_text(txt+"\\n", encoding="utf-8")\' '
            '&& [ -s task_result.md.tmp ] && mv -f task_result.md.tmp task_result.md || true\n'
            "fi\n"
        )
    elif spec.get("supports_stdin_charge"):
        exec_block = f"( {quoted_cmd} < charge.md > seat.out.txt 2> seat.err.txt )\n_rc=$?\n"
    elif mode == "readonly_audit":
        # Non-stdin multi-family adapters (e.g. kiro stream-json): bundle charge.md + inputs/* into
        # a single prompt and extract final assistant text from NDJSON/plain stdout into task_result.md.
        exec_block = (
            "{ cat charge.md; "
            'for f in inputs/*; do [ -f "$f" ] && printf \'\\n=== INPUT: %s ===\\n\' "$f" && cat "$f"; done; '
            "} > combined_charge.txt\n"
            f'( {quoted_cmd} "$(cat combined_charge.txt)" > seat.out.txt 2> seat.err.txt )\n'
            "_rc=$?\n"
            'if [ "$_rc" -eq 0 ] && [ -s seat.out.txt ]; then\n'
            '  python3 -B -c \'import json, pathlib; lines=pathlib.Path("seat.out.txt").read_text(encoding="utf-8", errors="replace").splitlines(); '
            'parts=[];\n'
            'for ln in lines:\n'
            '  try:\n'
            '    obj=json.loads(ln); t=obj.get("result") or obj.get("text") or obj.get("content") or ""\n'
            '    if isinstance(t, str) and t.strip(): parts.append(t.strip())\n'
            '  except Exception:\n'
            '    if ln.strip(): parts.append(ln.strip())\n'
            'out="\\n".join(parts).strip(); out and pathlib.Path("task_result.md.tmp").write_text(out+"\\n", encoding="utf-8")\' '
            '&& [ -s task_result.md.tmp ] && mv -f task_result.md.tmp task_result.md || true\n'
            "fi\n"
        )
    else:
        exec_block = f'( {quoted_cmd} "$(cat charge.md)" > seat.out.txt 2> seat.err.txt )\n_rc=$?\n'

    runner_script = (
        "#!/usr/bin/env bash\n"
        "set -uo pipefail\n"
        'if [ -n "${TMUX_PANE:-}" ]; then tmux set-option -p -t "$TMUX_PANE" remain-on-exit off 2>/dev/null || true; fi\n'
        f"cd {shlex.quote(seat_dir)} || exit 1\n"
        f"{exec_block}"
        'printf \'{"seat":"%s","rc":%s,"status":"exited"}\\n\' '
        f"{shlex.quote(seat)} \"$_rc\" > seat.meta.json.tmp.$$ && mv -f seat.meta.json.tmp.$$ seat.meta.json\n"
        'exit "$_rc"\n'
    )

    return {
        "ok": True,
        "mode": "dry_run",
        "topology": topology,
        "kit_mode": mode,
        "wave_id": wave,
        "seat_id": seat,
        "session_name": session_name,
        "seat_dir_posix": seat_dir,
        "adapter_id": adapter_id,
        "model_id": model_id,
        "effort": effort,
        "transport_argv": transport_argv,
        "seat_argv": full_inner_argv,
        "tmux_exact_session_target": f"={session_name}",
        "tmux_exact_pane_target": f"={session_name}:",
        "runner_script": runner_script,
        "runner_script_sha256": _sha256_bytes(runner_script.encode("utf-8")),
        "runner_script_lf_only": "\r" not in runner_script,
    }


def render_residue_probe_script(cfg: Mapping[str, Any], arena_marker: str) -> str:
    """Render a read-only POSIX script auditing host runtime dirs for isolated-arena residue."""
    marker = validate_safe_id(arena_marker, "arena_marker")
    roots = " ".join(f'"{r}"' for r in (cfg.get("residue_probe_roots") or ()))
    return (
        "#!/usr/bin/env bash\n"
        "set -u\n"
        f"MARKER={shlex.quote(marker)}\n"
        f"for d in {roots}; do\n"
        '  if [ -d "$d" ]; then\n'
        '    hits=$(grep -rl -- "$MARKER" "$d" 2>/dev/null | wc -l)\n'
        '    echo "RESIDUE_ROOT $d hits=$hits"\n'
        "  else\n"
        '    echo "RESIDUE_ROOT $d absent"\n'
        "  fi\n"
        "done\n"
        'echo "RESIDUE_PROBE_DONE"\n'
    )


def verify_isolated_seat_result(
    *,
    kit_dir: Path,
    manifest: Mapping[str, Any],
    parent_preimage_status: str,
    parent_postimage_status: str,
    live_tmux_sessions: Sequence[str] = (),
    session_name: str | None = None,
) -> dict[str, Any]:
    """Fail-closed post-run verifier for edit proof, read-only input integrity, parent purity, and orphan-zero closeout."""
    violations: list[dict[str, str]] = []
    root = kit_dir.resolve()

    # 1. Parent repo contamination check
    if parent_preimage_status != parent_postimage_status:
        violations.append({
            "code": "PARENT_TREE_CONTAMINATED",
            "detail": "parent workspace status changed during isolated seat execution",
        })

    # 2. Answer edit proof (must exist, be non-empty, and differ from preimage_sha256)
    res_name = str(manifest.get("result_filename", "task_result.md"))
    res_path = root / res_name
    if not res_path.is_file() or res_path.stat().st_size == 0:
        violations.append({"code": "ANSWER_MISSING_OR_EMPTY", "detail": res_name})
        answer_sha = None
    else:
        answer_sha = _sha256_file(res_path)
        if answer_sha == manifest.get("answer_preimage_sha256"):
            violations.append({
                "code": "ANSWER_UNEDITED_PREIMAGE",
                "detail": f"{res_name} still equals preimage {answer_sha}",
            })

    # 3. Read-only inputs immutability check
    for entry in manifest.get("files") or ():
        if entry.get("role") != "readonly_input":
            continue
        p = root / str(entry["path"])
        if not p.is_file() or _sha256_file(p) != entry.get("sha256"):
            violations.append({
                "code": "KIT_INPUT_MUTATED",
                "detail": f"readonly input {entry['path']} changed or disappeared",
            })

    # 4. Orphan-zero closeout check
    if session_name and session_name in set(live_tmux_sessions):
        violations.append({
            "code": "ORPHAN_SESSION_REMAINING",
            "detail": f"tmux session {session_name} is still alive after closeout",
        })

    return {
        "ok": len(violations) == 0,
        "result_path": res_name,
        "answer_sha256": answer_sha,
        "violations": violations,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos isolated-seat", description="Single/multi-machine WSL isolated seat deploy CLI.")
    add_three_layer_cli_arguments(parser)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("contract")
    p_plan = sub.add_parser("plan-launch")
    p_plan.add_argument("--wave-id", default="wave01")
    p_plan.add_argument("--seat-id", default="seat01")
    p_plan.add_argument("--adapter", default="cc")
    p_plan.add_argument("--model", default="model-a")
    p_plan.add_argument("--effort", default="high")
    p_plan.add_argument("--kit-mode", default=None)
    p_plan.add_argument("--emit-runner-script", default=None, help="Optional path to write the LF-only tmux runner script")
    p_seal = sub.add_parser("seal-kit")
    p_seal.add_argument("--kit-dir", required=True)
    p_seal.add_argument("--charge-file", required=True)
    p_seal.add_argument("--input-file", dest="input_files", action="append", default=[])
    p_seal.add_argument("--result-filename", default="task_result.md")
    p_ver = sub.add_parser("verify-result")
    p_ver.add_argument("--kit-dir", required=True)
    p_ver.add_argument("--manifest", required=True)
    p_ver.add_argument("--parent-preimage", default="clean")
    p_ver.add_argument("--parent-postimage", default="clean")
    p_ver.add_argument("--session-name", default=None)
    p_ver.add_argument("--live-session", dest="live_sessions", action="append", default=[])
    p_route = sub.add_parser("route-inventory")
    p_route.add_argument("--inventory-json", required=True)
    p_probe = sub.add_parser("render-residue-probe")
    p_probe.add_argument("--arena-marker", default="pwos-seat-arena")

    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config_json, args.input_json, args.manual_set)
        if args.cmd == "contract":
            out = {
                "ok": True,
                "kind": cfg["kind"],
                "topology": cfg["topology"],
                "allowed_topologies": cfg["allowed_topologies"],
                "adapters": sorted((cfg.get("adapters") or {}).keys()),
                "security_locked_keys": cfg["security_locked_keys"],
                "provenance": cfg.get("_config_provenance"),
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "plan-launch":
            plan = render_seat_launch_plan(
                cfg=cfg,
                wave_id=args.wave_id,
                seat_id=args.seat_id,
                adapter_id=args.adapter,
                model_id=args.model,
                effort=args.effort,
                kit_mode=args.kit_mode,
            )
            if args.emit_runner_script:
                Path(args.emit_runner_script).write_bytes(plan["runner_script"].encode("utf-8"))
            out = {k: v for k, v in plan.items() if k != "runner_script"}
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "seal-kit":
            charge_text = Path(args.charge_file).read_text(encoding="utf-8")
            manifest = build_sealed_kit(
                kit_dir=Path(args.kit_dir),
                charge_text=charge_text,
                input_files=[Path(x) for x in args.input_files],
                result_filename=args.result_filename,
                cfg=cfg,
            )
            print(json.dumps(manifest, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "verify-result":
            manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
            ver = verify_isolated_seat_result(
                kit_dir=Path(args.kit_dir),
                manifest=manifest,
                parent_preimage_status=args.parent_preimage,
                parent_postimage_status=args.parent_postimage,
                live_tmux_sessions=args.live_sessions,
                session_name=args.session_name,
            )
            print(json.dumps(ver, ensure_ascii=False, indent=2))
            return 0 if ver["ok"] else 2
        if args.cmd == "route-inventory":
            inv = json.loads(Path(args.inventory_json).read_text(encoding="utf-8"))
            res = resolve_adapter_capabilities(inv)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["ok"] else 2
        if args.cmd == "render-residue-probe":
            print(render_residue_probe_script(cfg, args.arena_marker), end="")
            return 0
    except (ConfigRefusal, IsolatedSeatRefusal) as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "code": "ISOLATED_SEAT_ERROR", "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
