# Single- and Multi-Machine WSL Zero-Context Isolated Seat Deploy

This specification defines the portable procedure, hard requirements, rules, patterns, and
antipatterns for launching **zero-context, sealed-kit worker seats** inside WSL2/Linux
using any configured CLI adapter set (`cc`, `kiro`, `codex`, `agy`, `muse`, `custom_cli`),
across both **single-machine** (`Windows host <-> local WSL2`) and **multi-machine**
(`host A -> SSH -> remote Linux/WSL host B`) topologies.

Backed deterministically by `pwos isolated-seat` (`src/patchwork_os/isolated_seat.py`) and
`config/isolated_seat.example.json`.

## 1. Two Supported Topologies

| Topology | Control Plane -> Execution Plane | Active Kit Root | Transport Invariants |
| :--- | :--- | :--- | :--- |
| `single_machine_wsl` | Local Windows host -> `wsl.exe -e tmux ...` -> local WSL2 | Native Linux ext4/tmp (`/tmp/pwos-seats/<wave>/<seat>`, `0700`) | Direct executable (`shell=False`, `CREATE_NO_WINDOW`); NEVER place active kits on `/mnt/<drive>/...` (DrvFS); translate paths with `wslpath -w` ONLY when an adapter resolves to a Windows PE binary. |
| `multi_machine_ssh_wsl` | Host A -> `ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -p <port>` -> remote WSL2/Linux | Native Linux ext4/tmp on remote host (`/tmp/pwos-seats/<wave>/<seat>`, `0700`) | LF-only base64 stdin transport (`stdin=DEVNULL` on probes), `ConnectTimeout=10`, `ServerAliveInterval=15`, OS-portable timeout reap (`taskkill /F /T` on Windows, `os.killpg SIGKILL` on POSIX). |

## 2. Capability-Decoupled Adapter Routing (`cc` + Multi-Family `kiro` + Extensible)

Model-family independence is decoupled from the number of installed CLI binaries.
Even a host with only **two CLI adapters** (for example, one single-family adapter such as
`cc` plus one multi-family adapter such as `kiro` exposing multiple distinct model families
via `kiro-cli chat --list-models --format json`) achieves `full_cross_family` separation
(`composer != validator != synthesizer`, `allow_self_validation: false`) when routed through
`deploy_cli.resolve_adapter_capabilities()` and `pwos isolated-seat route-inventory`.

- **Single-family adapter (`cc`) zero-context headless shape**:
  `claude -p --tools "" --strict-mcp-config --disable-slash-commands --model <resolved> --effort <effort> --output-format json < charge.md`
- **Multi-family adapter (`kiro`) zero-context headless shape**:
  1. Probe live model catalog first: `kiro-cli chat --list-models --format json`.
  2. Refuse implicit aliases (`auto`, `default`, empty string) and models absent from the live catalog.
  3. Launch with explicit model & engine: `kiro-cli chat --no-interactive --model <explicit> --agent-engine v3 --output-format stream-json`.
  4. Never pass `--trust-all-tools` on `readonly_audit` sealed kits (`BYPASS_ON_READONLY_REFUSED`).

## 3. Eight-Stage Canonical Procedure

1. **Stage 1 — Pre-Flight & Topology Check**: Verify `tmux`, adapter binaries, live model catalogs, and free memory; verify `uv` virtual environments live outside the sealed kit when Python tooling is needed.
2. **Stage 2 — Capability Routing**: Resolve `(adapter_id, model_family, model_id)` per role via `pwos isolated-seat route-inventory`, enforcing `SELF_VALIDATION_FORBIDDEN`.
3. **Stage 3 — Sealed-Kit Materialization (`0700`)**: Copy `charge.md`, preimage-seeded `task_result.md`, and EVERY declared read-only input file directly INSIDE `inputs/` inside the seat `cwd` (zero parent-relative paths, zero symlinks outside `cwd`). Emit `kit_manifest.json` with SHA-256 hashes.
4. **Stage 4 — Environment Sanitization**: Wrap execution with `env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u CLAUDECODE ... LC_ALL=C.UTF-8` so parent proxy, session, and instruction-file ambient state cannot bleed into the seat.
5. **Stage 5 — Detached Zero-Zombie `tmux` Launch (`seat-<wave>--<seat>`)**:
   - Force `tmux set-option -p -t "$TMUX_PANE" remain-on-exit off` on line 1.
   - Run the CLI inside an isolated subshell `( cli_cmd )` so `exit N`, `exec`, or `set -e` always records the exact exit code before atomically publishing `seat.meta.json`.
   - Use exact `tmux` targets: `=seat-<wave>--<seat>` for session verbs (`has-session`, `kill-session`) and trailing colon `=seat-<wave>--<seat>:` for pane verbs (`capture-pane`, `display-message`).
6. **Stage 6 — Non-Intrusive Event-Driven Wait**: Watch `seat.meta.json` / `done.json` via canonical watcher (`pwos wait-decision` / event waiter); never spin shell `sleep` loops; inspect `tmux capture-pane` on anomaly or quota limit.
7. **Stage 7 — Contamination, Edit-Proof & Residue Verification**:
   - Confirm `task_result.md` SHA-256 differs from `answer_preimage_sha256` (`ANSWER_UNEDITED_PREIMAGE`).
   - Confirm every `readonly_input` SHA-256 is unchanged (`KIT_INPUT_MUTATED`).
   - Confirm parent repository status preimage equals postimage (`PARENT_TREE_CONTAMINATED`).
   - Run `pwos isolated-seat render-residue-probe` to audit runtime session directories for arena references.
8. **Stage 8 — Orphan-Zero Closeout & Reap**: Verify `session_id` + `session_created`, detached state, and protected globs (`srv-*`, `arena-*`, `operator-*`) before killing only owned `seat-*` sessions and removing temp kits (`orphan_count == 0`).

## 4. Ten Hard Rules & Requirements (`R1..R10`)

- **R1 (Zero Parent Context Bleed)**: Sealed kits contain ONLY `charge.md`, preimage `task_result.md`, and copied `inputs/*`; parent `.git`, `.env`, keys, and parent conversation history are forbidden (`KIT_FORBIDDEN_MARKER`).
- **R2 (No Active Kits on DrvFS)**: Active kits under `/mnt/<drive>/...` are refused (`DRVFS_ACTIVE_KIT_FORBIDDEN`) due to metadata/chmod loss, slow I/O, and symlink mismatch.
- **R3 (No `context-outside-seat-cwd`)**: Never point a seat to `../context/` or a symlink targeting outside the seat `cwd`; copy every read-only file directly into `<seat_dir>/inputs/` (`KIT_SYMLINK_FORBIDDEN`).
- **R4 (PE Binary Path Translation Discipline)**: Never pass Linux `/mnt/<drive>/...` paths to a Windows PE binary (`Settings file not found C:\mnt\c\...`); translate explicitly with `wslpath -w` only when the resolved executable is PE.
- **R5 (LF-Only Stdin Over SSH)**: Always encode multi-line remote scripts as LF-only UTF-8 base64 piped over stdin so Windows CRLF (`set: pipefail\r`) and PowerShell/OpenSSH quote-stripping cannot corrupt execution.
- **R6 (Read-Only Kit Bypass Prohibition)**: Never pass `--yolo`, `--dangerously-skip-permissions`, or `--trust-all-tools` on `readonly_audit` kits (`BYPASS_ON_READONLY_REFUSED`).
- **R7 (Preimage Edit Proof)**: Seed `task_result.md` with a recorded SHA-256 preimage and refuse unchanged output (`ANSWER_UNEDITED_PREIMAGE`).
- **R8 (Parent-Child Lease Prefix Isolation)**: Parent sessions must never claim `.scratch/session-state/<owner>` or `.../tasks` (`RESULT_LEASE_REFUSED`).
- **R9 (Tmux Namespace Separation)**: Owned seats use `seat-<wave>--<seat>`; long-lived services use `srv-*` and operator sessions use `arena-*` / `operator-*` and are protected from reap.
- **R10 (Explicit Model Catalog Pinning)**: Multi-family CLI adapters must resolve models against their live catalog (`--list-models --format json`) and refuse `auto`/`default`.

## 5. Fourteen Empirical Patterns & Antipatterns Catalog

| ID | Class | Failure Mode / Mechanism | Deterministic Remedy |
| :--- | :--- | :--- | :--- |
| `drvfs-path-passed-to-windows-binary` | Antipattern | Passing `/mnt/c/...` to a PE binary causes immediate exit (`Settings file not found`). | Keep active kits on native Linux `/tmp/...`; translate via `wslpath -w` only for PE binaries. |
| `context-outside-seat-cwd` | Antipattern | Relative `../context` or symlink outside seat `cwd` fails restricted read tools. | `build_sealed_kit` copies all declared files into `<seat_dir>/inputs/` and refuses symlinks. |
| `parent-env-and-rules-bleed` | Antipattern | Ambient `CLAUDECODE`, proxy, or parent repo rules leak into an independent seat. | Launch via `env -u ...`, isolated cwd, `--strict-mcp-config`, `--disable-slash-commands`. |
| `ssh-crlf-and-stdin-hang` | Antipattern | CRLF line endings trigger `set: pipefail\r` and open stdin hangs SSH probes. | Send LF-only base64 scripts over stdin; pass `stdin=DEVNULL` for non-piped probes. |
| `proxy-env-breaks-loopback` | Antipattern | Inherited `HTTP_PROXY`/`HTTPS_PROXY` hijacks loopback `127.0.0.1` calls. | Strip proxy vars in `env_strip_vars` before launching seats or loopback checks. |
| `single-adapter-family-conflation` | Antipattern | Treating 2 CLI binaries as only 2 model families blocks cross-family triads. | Route by `(adapter_id, model_family, model_id)` via `resolve_adapter_capabilities`. |
| `bypass-flag-on-readonly-kit` | Antipattern | Passing `--yolo` / `--trust-all-tools` on read-only audit kits breaks least privilege. | `BYPASS_ON_READONLY_REFUSED` fail-closed guard on `readonly_audit` mode. |
| `unedited-preimage-answer-accepted` | Antipattern | Seat exits 0 without editing template `task_result.md`. | Record `answer_preimage_sha256` and refuse equal digest (`ANSWER_UNEDITED_PREIMAGE`). |
| `orphan-tmux-seat-leak` | Antipattern | Crashed or abandoned seats linger in tmux consuming RAM. | Verify `ORPHAN_SESSION_REMAINING == 0` on closeout while protecting `srv-*`/`arena-*`. |
| `remain-on-exit-zombie` | Antipattern | `remain-on-exit on` leaves dead panes looking alive to `tmux has-session`. | Force `remain-on-exit off` on line 1 and wrap CLI in subshell `( ... )` with atomic `seat.meta.json`. |
| `parent-child-lease-prefix-collision` | Antipattern | Parent claims `session-state/<owner>/tasks`, blocking child result lease. | Enforce `verify_parent_child_lease_isolation` (`RESULT_LEASE_REFUSED`). |
| `kiro-unverified-default-model` | Antipattern | Relying on `auto` or unverified model slug hides which family actually ran. | Probe `kiro-cli chat --list-models --format json` and require explicit allowlisted slug. |
| `drvfs-exec-bit-drift` | Antipattern | DrvFS marks every file executable while native ext4 requires `chmod +x`. | Explicitly invoke interpreters (`bash script.sh`) or pin mode `100755` in Git. |
| `runtime-session-residue-unprobed` | Antipattern | Isolated run leaves untracked host session transcripts referencing sensitive arena paths. | Run `pwos isolated-seat render-residue-probe` after every wave to audit residue. |
