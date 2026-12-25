<!-- SPDX-License-Identifier: Apache-2.0 -->
# Native Interactive Launcher (`wt_interactive`) & Cross-OS Continuity Stress-Test

## Interactive-First Policy (Session-0 Headless Fallback Only)

Scheduled and unattended orchestration tasks default to **observable native interactive terminals** (`wt_interactive` on Windows Terminal `wt.exe -w 0 nt` when `ProcessIdToSessionId > 0`, or native `tmux`/terminal on Linux/WSL) rather than opaque headless `--print` sessions:

1. **OS Scheduler (`InteractiveToken` / `systemd --user`)** invokes a deterministic wrapper (`cmd`/`ps1`/`sh`).
2. **GUI Session Detection (`detect_gui_session`)** verifies `ProcessIdToSessionId > 0` and terminal availability:
   - **GUI present**: opens a visible tab (`wt_interactive` / `linux_tmux_interactive`) so the operator can observe, steer, or take over directly.
   - **Session 0 / no GUI**: degrades explicitly to `headless_session0_fallback` (`--print` / `exec`) and records `headless_fallback_used: true` in the sealed receipt.
3. **Dynamic Binary Introspection**: probes live `--help` flags (`resolve_effort_flag`, `parse_effort_choices`) to translate unified `--yolo`, `--auto`, `--model`, and `--effort` options without hardcoding vendor model names or version-specific flags.
4. **Native Cross-OS Continuity Stress-Test**: verifies Git `HEAD` parity, Memory-Vault pointer-only checkpoint SHA-256 identity, projected host rules, and active hook bindings across all 5 runtimes × native Windows/Linux hosts **outside** any embedded `xterm` sandbox.
