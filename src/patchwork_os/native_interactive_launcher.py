# SPDX-License-Identifier: Apache-2.0
"""Clean-room native interactive OS-terminal launcher (wt_interactive + Session-0 headless fallback).

Generalizes the interactive-first launcher contract:
- Default mode is `wt_interactive` (Windows Terminal tab `wt.exe -w 0 nt` when GUI desktop
  `ProcessIdToSessionId > 0`, or native Linux `tmux`/terminal when interactive).
- Headless non-interactive `--print`/`exec` mode is strictly reserved as a Session-0 / no-GUI
  fallback (or explicit opt-in), never the default for operator-observable workflows.
- Dynamic flag translation (`--yolo`, `--auto`, `--model`, `--effort`) driven strictly from
  config JSON and live binary `--help` introspection (zero hardcoded vendor models or paths).
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence


class LauncherContractError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def detect_gui_session() -> Dict[str, Any]:
    """Check whether a live interactive desktop terminal surface exists (vs Session 0 headless)."""
    if os.name == "nt":
        try:
            sid = ctypes.c_ulong(0)
            ok = ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid))
            session_id = int(sid.value) if ok else -1
            wt_exe = shutil.which("wt.exe") or shutil.which("wt")
            return {
                "os": "windows",
                "session_id": session_id,
                "gui_available": session_id > 0 and bool(wt_exe),
                "terminal_bin": wt_exe,
            }
        except OSError as exc:
            return {"os": "windows", "session_id": -1, "gui_available": False, "error": str(exc)}
    tmux = shutil.which("tmux")
    has_disp = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return {
        "os": platform.system().lower(),
        "session_id": None,
        "gui_available": bool(tmux or has_disp),
        "terminal_bin": tmux,
    }


def parse_effort_choices(help_text: str, fallback: Sequence[str] = ("low", "medium", "high", "xhigh")) -> List[str]:
    """Extract allowed effort values dynamically from a CLI binary's --help output."""
    for pat in (
        r"(?:effort|reasoning-effort)[^\n]*\(([a-z]+(?:\|[a-z]+)+)\)",
        r"(?:effort|reasoning-effort)[^\n]*:\s*([a-z]+(?:\|[a-z]+)+)",
        r"effort[^\n]*\(e\.g\.\s*([a-z,\s]+)\)",
    ):
        m = re.search(pat, help_text, re.I)
        if m:
            vals = [t.strip().lower() for t in re.split(r"[|,]", m.group(1)) if t.strip()]
            if len(vals) >= 2:
                return vals
    return list(fallback)


def resolve_effort_flag(help_flags: Sequence[str], candidates: Sequence[str]) -> str:
    """Choose the first effort flag supported by the live binary (e.g. --effort vs --reasoning-effort)."""
    flag_set = set(help_flags)
    for cand in candidates:
        if cand.startswith("-c:"):
            return cand
        if cand in flag_set:
            return cand
    return candidates[-1] if candidates else "--effort"


def plan_native_launch(
    *,
    runtime: str,
    binary: str,
    runtime_spec: Mapping[str, Any],
    help_flags: Sequence[str] = (),
    help_text: str = "",
    yolo: bool = False,
    auto: bool = False,
    model: Optional[str] = None,
    effort: Optional[str] = None,
    prompt_text: Optional[str] = None,
    passthrough: Sequence[str] = (),
    session_info: Optional[Mapping[str, Any]] = None,
    cwd: Path = Path("."),
    tab_title: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a deterministic dry-run native launch plan (wt_interactive default; Session-0 headless fallback)."""
    sess = dict(session_info) if session_info is not None else detect_gui_session()
    gui_ok = bool(sess.get("gui_available"))
    headless = not gui_ok
    ft = runtime_spec.get("flag_translation") or {}

    argv: List[str] = [binary]
    sub = runtime_spec.get("subcommand_headless") if headless else runtime_spec.get("subcommand_interactive")
    argv.extend(sub or [])
    if yolo:
        argv.extend(ft.get("yolo") or [])
    elif auto:
        argv.extend(ft.get("auto") or [])
    if model:
        argv.extend([ft.get("model_flag") or "--model", model])
    if effort:
        choices = parse_effort_choices(help_text, runtime_spec.get("default_effort_choices") or ("low", "medium", "high", "xhigh"))
        eff = effort.strip().lower()
        if eff not in choices:
            raise LauncherContractError("UNSUPPORTED_EFFORT", f"{runtime} supports {choices}, got {eff!r}")
        eflag = resolve_effort_flag(help_flags, ft.get("effort_flag_candidates") or ("--effort",))
        if eflag.startswith("-c:"):
            argv.extend(["-c", f"{eflag[3:]}{eff}"])
        else:
            argv.extend([eflag, eff])
    argv.extend(passthrough)
    if prompt_text:
        if headless:
            argv.extend(ft.get("headless_prompt_args") or [])
            argv.append(prompt_text)
        else:
            pm = str(ft.get("interactive_prompt_mode") or "positional")
            if pm.startswith("flag:"):
                argv.extend([pm[5:], prompt_text])
            else:
                argv.append(prompt_text)

    if headless:
        mode = "headless_session0_fallback"
        wrapper_argv = argv
    elif sess.get("os") == "windows":
        mode = "wt_interactive"
        title = tab_title or f"pwos-{runtime}"
        wrapper_argv = [str(sess.get("terminal_bin") or "wt.exe"), "-w", "0", "nt", "--title", title, "-d", str(cwd), *argv]
    else:
        mode = "linux_tmux_interactive"
        title = re.sub(r"[^A-Za-z0-9_-]", "_", tab_title or f"pwos-{runtime}")
        wrapper_argv = [str(sess.get("terminal_bin") or "tmux"), "new-session", "-d", "-s", title, "-c", str(cwd), "--", *argv]

    plan = {
        "schema_version": 1,
        "kind": "pwos-native-interactive-launch-plan",
        "runtime": runtime,
        "launch_mode": mode,
        "headless_fallback_used": headless,
        "session_info": sess,
        "inner_argv": argv,
        "wrapper_argv": wrapper_argv,
        "executed": False,
    }
    plan["plan_sha256"] = "sha256:" + hashlib.sha256(
        json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return plan
