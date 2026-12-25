<!-- SPDX-License-Identifier: Apache-2.0 -->
# Embedded Vanilla-UI PTY / WSL Terminal & Runtime × Model × Effort Launch/Reap Skeleton

## Why Three Separate UI Silos Previously Existed

Earlier iterations of Patchwork-OS split terminal and runtime lifecycle capabilities across three disconnected surfaces:

1. **`pwos serve` (`assets/index.html` + `web.py` + `terminal.py`)**: Provided a minimal `cc`/`codex`/`agy`/`muse` form (`model`, `effort`, `task`/`terminal`) backed by POSIX `pty.openpty()` / Windows `winpty`, but lacked `kiro`, ANSI rendering, workspace/permission isolation selectors, ROI cards, and graph views.
2. **`pwos cmd` (`assets/pwos_cmd.html` + `pwos_cmd.js` + `_cmd_panes.py`)**: Provided a zero-CDN vanilla-UI ANSI terminal (`data-terminal-engine="zero-cdn-ansi"`), POSIX PTY + Windows Job Object lifecycle, and read-only/take-control leases, but locked launch profiles strictly to `echo-worker` and `pty-echo` with no runtime/model/effort configurator.
3. **`pwos cockpit-v2` (`assets/cockpit_v2.html` + `template_generator.py`)**: Provided the 5-axis ROI selector, pull-only mailbox, memory/alerts dock, clickable topology modal, and drag-and-drop layout studio, while leaving `#terminal-panel` as a read-only chord placeholder.

## Unified Clean-Room Architecture

This architecture consolidates all three layers under one config-driven (`config-json < input-json < --set`), zero-hardcoding skeleton:

| Layer | Transport Options | Governance / Safety Invariant |
| :--- | :--- | :--- |
| **Renderer (Browser)** | `zero-cdn-ansi-pty` (default, zero external CDN) or opt-in local vendored `local-xterm-js` | Zero `innerHTML`, zero external URLs, starts strictly `READ ONLY` until explicit `Take Control` |
| **Process / PTY Backend** | `native-posix-pty` (`pty.openpty()`), `win-conpty` (`winpty` + Windows Job Object), `wsl-pty-bridge` (`wsl.exe -e` POSIX PTY) | OS process birth identity (`FILETIME` / `/proc/<pid>/stat` start ticks), never PID-only checks |
| **Runtime × Model × Effort Catalog** | 5 config-driven families (`claude`, `codex`, `agy`, `kiro`, `muse`), effort tiers (`low`/`medium`/`high`/`xhigh`), workspace (`isolated-worktree`/`read-only-ssot`/`workspace-home`), permission (`standard-safe`/`workspace-auto`/`explicit-opt-in-bypass`) | No vendor CLI binary, account, or model ID hardcoded in code; operator supplies bindings in config JSON |
| **Lifecycle & Orphan-Zero Reap** | `Launch Session` -> `READ ONLY` observe -> `Take Control` / `Release` -> `End & Reap` | Verifies process birth before termination and emits an orphan-zero reap receipt |

## Interactive Drag-and-Drop Integration

`pwos template-gen` includes `runtime_launch_reap` as a first-class draggable feature tile (`config/template_generator.example.json`), allowing operators to reposition the embedded terminal and runtime launcher/reaper across `top_rail`, `main_left`, `main_right`, and `bottom_dock`, test `Launch` / `Take Control` / `Send` / `Ctrl+C` / `End & Reap` interactively on loopback, and export the canonical layout JSON.
