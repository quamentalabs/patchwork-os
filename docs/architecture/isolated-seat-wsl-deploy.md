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

- **Single-family adapter (`cc`) two explicit isolation modes** (selected via `--kit-mode readonly_audit` [default] or `--kit-mode scoped_write`):
  - **Mode A (`readonly_audit`, default — Zero-Tool Stdin Bundle)**: `claude -p --tools "" --strict-mcp-config --disable-slash-commands --model <resolved> --effort <effort> --output-format json`. Because `--tools ""` disables every file/shell tool, the emitted `run_seat.sh` runner concatenates `charge.md` + `inputs/*` onto stdin and atomically extracts the stdout JSON `result` field into `task_result.md` so both zero-tool sandboxing and `ANSWER_UNEDITED_PREIMAGE` edit proof hold simultaneously.
  - **Mode B (`scoped_write` — File-Tool Kit Edit)**: `claude -p --tools "Read,Edit,Write" --permission-mode acceptEdits --strict-mcp-config --disable-slash-commands --model <resolved> --effort <effort> --output-format json < charge.md`. The seat reads `inputs/*` and edits `task_result.md` directly inside the `0700` kit `cwd`.
- **Multi-family adapter (`kiro`) zero-context headless shape** (also supports `--kit-mode readonly_audit` [default] and `--kit-mode scoped_write`):
  1. Probe live model catalog first: `kiro-cli chat --list-models --format json`.
  2. Refuse implicit aliases (`auto`, `default`, empty string) and models absent from the live catalog.
  3. In `readonly_audit` mode, `run_seat.sh` bundles `charge.md` + `inputs/*` into `combined_charge.txt`, invokes `kiro-cli chat --no-interactive --model <explicit> --agent-engine v3 --output-format stream-json "$(cat combined_charge.txt)"`, and atomically extracts the streamed assistant text into `task_result.md` (in `scoped_write` mode, passes `charge.md` directly so the seat edits `task_result.md` in `cwd`).
  4. Never pass `--trust-all-tools` on `readonly_audit` sealed kits (`BYPASS_ON_READONLY_REFUSED`).

## 3. Eight-Stage Canonical Procedure (Exact Runnable CLI Commands)

**Execution Host & CLI Convention**:
- `pwos isolated-seat` is the deterministic **planner, kit sealer, runner-script emitter, and post-run verifier** (dry-run by default; it never opens remote sockets or starts processes on its own).
- Set `PWOS_BIN="${HOME}/venvs/pwos/bin/pwos"` (external isolated `uv` venv; or `PYTHONPATH=src python3 -B -m patchwork_os` from the Patchwork-OS checkout). All POSIX commands below run inside a **WSL2 or Linux shell**. From Windows PowerShell, wrap the same POSIX steps via `wsl.exe -- bash -lc '<cmd>'` (or invoke the emitted `wsl.exe -e tmux ...` directly in Stage 5 once the kit is staged in WSL2 `/tmp/pwos-seats/...`).

1. **Stage 1 — Pre-Flight, Content-Hashed Parent Preimage Capture & Topology Config**:
   - Verify `tmux`, adapter CLI binaries (`claude`, `kiro-cli`, or custom CLI), and auth status on the execution host (local WSL2 or remote Linux/WSL host B).
   - **Capture a content-hashed parent repository preimage BEFORE launching any seat** (catches further mutations to already-dirty files AND ignored `.env`/settings files, avoiding predictable `/tmp` filenames via `mktemp`):
     ```bash
     PRE_IMG=$(mktemp -t pwos_parent_preimage.XXXXXX)
     { git status --porcelain; git diff HEAD; sha256sum AGENTS.md CLAUDE.md .env .claude/settings.json 2>/dev/null || true; }        | sha256sum | awk '{print $1}' > "$PRE_IMG"
     ```
   - For `multi_machine_ssh_wsl`: verify host B's SSH host key out-of-band (or pin its verified fingerprint in `~/.ssh/known_hosts`) so `BatchMode=yes` + `StrictHostKeyChecking=yes` succeeds non-interactively, configure key auth in `~/.ssh/config` for `worker-wsl-host`, and set `multi_machine_ssh_wsl` in your config JSON:
     ```json
     "multi_machine_ssh_wsl": {
       "ssh_executable": "ssh",
       "host_alias": "worker-wsl-host",
       "port": 2222,
       "jump_host": "",
       "batch_mode": true,
       "strict_host_key_checking": "yes",
       "connect_timeout_seconds": 10,
       "server_alive_interval_seconds": 15,
       "arena_root_posix": "/tmp/pwos-seats",
       "lf_only_base64_stdin": true
     }
     ```
   - Verify `uv` virtual environments live outside the sealed kit when Python tooling is needed.
2. **Stage 2 — Capability Routing (`cc` + Multi-Family `kiro` + Extensible)**:
   - Write an inventory JSON array listing each available `(adapter_id, model_family, model_id)` tuple (populated from live `--list-models --format json` probes):
     ```bash
     INV_JSON=$(mktemp -t pwos_inventory.XXXXXX.json)
     cat <<'EOF' > "$INV_JSON"
     [
       {"adapter_id": "cc",   "model_family": "family-alpha", "model_id": "alpha-1"},
       {"adapter_id": "kiro", "model_family": "family-beta",  "model_id": "beta-1"},
       {"adapter_id": "kiro", "model_family": "family-gamma", "model_id": "gamma-1"}
     ]
     EOF
     "$PWOS_BIN" isolated-seat --config-json config/isolated_seat.example.json        route-inventory --inventory-json "$INV_JSON"
     ```
   - Backed internally by `patchwork_os.deploy_cli.resolve_adapter_capabilities()`, verifying `SELF_VALIDATION_FORBIDDEN` and reporting `full_cross_family` when distinct model families >= roles even on 2 CLI binaries.
3. **Stage 3 — Sealed-Kit Materialization (`0700`)**:
   - Run:
     ```bash
     "$PWOS_BIN" isolated-seat --config-json config/isolated_seat.example.json        seal-kit --kit-dir /tmp/pwos-seats/w01/s01 --charge-file charge.md        --input-file evidence_a.txt --result-filename task_result.md
     ```
   - Copies `charge.md`, preimage-seeded `task_result.md`, and EVERY declared read-only input directly inside `<kit-dir>/inputs/` (zero symlinks, zero `../` parent paths) and writes `kit_manifest.json` with SHA-256 digests.
4. **Stage 4 — Environment Sanitization & Exact Runner Emission**:
   - Run (single-machine local WSL2; add `--kit-mode scoped_write` for Mode B direct file-tool edits):
     ```bash
     "$PWOS_BIN" isolated-seat --config-json config/isolated_seat.example.json        plan-launch --wave-id w01 --seat-id s01 --adapter cc --model <explicit-model>        --kit-mode readonly_audit --emit-runner-script /tmp/pwos-seats/w01/s01/run_seat.sh
     ```
   - For multi-machine SSH->WSL, add `--set topology=multi_machine_ssh_wsl --set multi_machine_ssh_wsl.host_alias=worker-wsl-host`.
   - The emitted command wraps execution with the COMPLETE configured `env_strip_vars` list:
     `env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u CLAUDECODE -u PARENT_SESSION_ID -u PARENT_WORKSPACE_ROOT LC_ALL=C.UTF-8`
     so ambient proxy and parent-session variables cannot bleed into the seat. (Note: `env -u` strips environment variables; to also isolate user-scope `~/.claude` or `~/.kiro` instruction files on the execution host, launch under a dedicated low-privilege OS user or pass adapter-specific setting isolation flags.)
5. **Stage 5 — Detached Zero-Zombie `tmux` Launch (`seat-<wave>--<seat>`)**:
   - Review `transport_argv` and `run_seat.sh`, then launch detached:
     - **Single-machine local WSL2** (from Windows PowerShell or directly inside WSL2):
       ```bash
       # Inside WSL2:
       tmux new-session -d -s seat-w01--s01 -c /tmp/pwos-seats/w01/s01 bash /tmp/pwos-seats/w01/s01/run_seat.sh
       # Or from Windows PowerShell:
       wsl.exe -e tmux new-session -d -s seat-w01--s01 -c /tmp/pwos-seats/w01/s01 bash /tmp/pwos-seats/w01/s01/run_seat.sh
       ```
     - **Multi-machine SSH->WSL** (copy `0700` kit to host B, then launch via LF-only base64 stdin using a `mktemp` remote script):
       ```bash
       tar -C /tmp/pwos-seats/w01 -czf - s01 | ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -p 2222 worker-wsl-host          'mkdir -p -m 0700 /tmp/pwos-seats/w01 && tar -C /tmp/pwos-seats/w01 -xzf -'
       printf 'tmux new-session -d -s seat-w01--s01 -c /tmp/pwos-seats/w01/s01 bash /tmp/pwos-seats/w01/s01/run_seat.sh
'          | base64 -w0 | ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -p 2222 worker-wsl-host          's=$(mktemp /tmp/.pwos_seat.XXXXXX); base64 -di > "$s" && LC_ALL=C.UTF-8 bash "$s"; rc=$?; rm -f "$s"; exit $rc'
       ```
   - `run_seat.sh` forces `tmux set-option -p -t "$TMUX_PANE" remain-on-exit off` on line 1, runs the CLI inside an isolated subshell `( ... )` to capture exact exit code `_rc`, extracts stdout output into `task_result.md` in `readonly_audit` mode, and atomically writes `seat.meta.json` (`{"seat":"s01","rc":0,"status":"exited"}`).
   - Use exact `tmux` targets: `=seat-<wave>--<seat>` for session verbs (`has-session`, `kill-session`) and trailing colon `=seat-<wave>--<seat>:` for pane verbs (`capture-pane`, `display-message`).
6. **Stage 6 — Non-Intrusive Completion Wait (Single- & Multi-Machine)**:
   - Wait for `seat.meta.json` (written atomically by `run_seat.sh` upon subshell exit):
     - Single-machine WSL2: wait for `/tmp/pwos-seats/w01/s01/seat.meta.json` (or integrate with a decision ledger via `"$PWOS_BIN" wait-decision --config-json config/domain_cmd_store.example.json --store-root <dir> --after-seq auto --timeout 300`).
     - Multi-machine SSH->WSL (bounded timeout + tmux liveness check until `seat.meta.json` lands):
       ```bash
       ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -p 2222 worker-wsl-host          'SECONDS=0; until [ -f /tmp/pwos-seats/w01/s01/seat.meta.json ] || [ "$SECONDS" -ge 900 ] || ! tmux has-session -t =seat-w01--s01 2>/dev/null; do sleep 2; done; cat /tmp/pwos-seats/w01/s01/seat.meta.json'
       ```
   - On anomaly or quota limit, inspect `tmux capture-pane -p -t =seat-w01--s01:` (locally or over SSH).
7. **Stage 7 — Contamination, Edit-Proof & Residue Verification**:
   - For **multi-machine SSH->WSL**, retrieve the ENTIRE executed remote kit (`task_result.md` AND remote `inputs/*`) into a fresh verification directory so `KIT_INPUT_MUTATED` checks the ACTUAL remote files on host B (not an untouched host A copy), and collect live remote tmux sessions:
     ```bash
     VERIFY_KIT=$(mktemp -d -t pwos_verify_kit.XXXXXX)
     ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -p 2222 worker-wsl-host        'tar -C /tmp/pwos-seats/w01/s01 -czf - task_result.md inputs' | tar -C "$VERIFY_KIT" -xzf -
     LIVE_FLAGS=()
     while IFS= read -r s; do [ -n "$s" ] && LIVE_FLAGS+=(--live-session "$s"); done        < <(ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -p 2222 worker-wsl-host 'tmux list-sessions -F "#S" 2>/dev/null || true')
     ```
     (For single-machine WSL2, set `VERIFY_KIT=/tmp/pwos-seats/w01/s01` and populate `LIVE_FLAGS` from local `tmux list-sessions -F "#S" 2>/dev/null || true`.)
   - Compute post-run parent content hash with the exact Stage 1 formula and run `verify-result`:
     ```bash
     POST_HASH=$({ git status --porcelain; git diff HEAD; sha256sum AGENTS.md CLAUDE.md .env .claude/settings.json 2>/dev/null || true; } | sha256sum | awk '{print $1}')
     "$PWOS_BIN" isolated-seat --config-json config/isolated_seat.example.json        verify-result --kit-dir "$VERIFY_KIT"        --manifest /tmp/pwos-seats/w01/s01/kit_manifest.json        --parent-preimage "$(cat "$PRE_IMG")"        --parent-postimage "$POST_HASH"        --session-name seat-w01--s01 "${LIVE_FLAGS[@]}"
     ```
   - Refuses `ANSWER_UNEDITED_PREIMAGE`, `KIT_INPUT_MUTATED`, `PARENT_TREE_CONTAMINATED`, and `ORPHAN_SESSION_REMAINING`.
   - Emit and run the read-only host residue audit (on local WSL2 or piped over SSH to host B):
     ```bash
     PROBE_SH=$(mktemp -t pwos_residue_probe.XXXXXX.sh)
     "$PWOS_BIN" isolated-seat --config-json config/isolated_seat.example.json        render-residue-probe --arena-marker pwos-seats > "$PROBE_SH" && bash "$PROBE_SH" && rm -f "$PROBE_SH"
     ```
8. **Stage 8 — Orphan-Zero Closeout & Reap**:
   - Confirm `tmux has-session -t =seat-w01--s01` is gone (or reap only owned `seat-*` sessions via `tmux kill-session -t =seat-w01--s01` while protecting `srv-*`, `arena-*`, `operator-*` matching `protected_tmux_globs`), remove `/tmp/pwos-seats/w01/s01` (and remote `/tmp/pwos-seats/w01/s01` on host B), remove `$PRE_IMG`, `$INV_JSON`, and `$VERIFY_KIT`, and verify `ORPHAN_SESSION_REMAINING` does not trigger (`orphan_count == 0`).

## 4. Ten Hard Rules & Requirements (`R1..R10`)

- **R1 (Zero Parent Context Bleed)**: Sealed kits contain strictly kit-local artifacts (`charge.md`, preimage `task_result.md`, copied `inputs/*`, plus runtime metadata `kit_manifest.json`, `run_seat.sh`, `seat.meta.json`, `seat.out.txt`/`seat.err.txt`); parent `.git`, `.env`, keys, and parent conversation history are forbidden (`KIT_FORBIDDEN_MARKER`).
- **R2 (No Active Kits on DrvFS)**: Active kits under `/mnt/<drive>/...` are refused (`DRVFS_ACTIVE_KIT_FORBIDDEN`) due to metadata/chmod loss, slow I/O, and symlink mismatch.
- **R3 (No `context-outside-seat-cwd`)**: Never point a seat to `../context/` or a symlink targeting outside the seat `cwd`; copy every read-only file directly into `<seat_dir>/inputs/` (`KIT_SYMLINK_FORBIDDEN`).
- **R4 (PE Binary Path Translation Discipline)**: Never pass Linux `/mnt/<drive>/...` paths to a Windows PE binary (`Settings file not found C:\mnt\c\...`); translate explicitly with `wslpath -w` only when the resolved executable is PE.
- **R5 (LF-Only Stdin Over SSH)**: Always encode multi-line remote scripts as LF-only UTF-8 base64 piped over stdin so Windows CRLF (`set: pipefail\r`) and PowerShell/OpenSSH quote-stripping cannot corrupt execution.
- **R6 (Read-Only Kit Bypass Prohibition)**: Never pass `--yolo`, `--dangerously-skip-permissions`, or `--trust-all-tools` on `readonly_audit` kits (`BYPASS_ON_READONLY_REFUSED`).
- **R7 (Preimage Edit Proof)**: Seed `task_result.md` with a recorded SHA-256 preimage and refuse unchanged output (`ANSWER_UNEDITED_PREIMAGE`).
- **R8 (Parent-Child Lease Prefix Isolation)**: Parent sessions must never claim child task-state prefixes such as `<work-dir>/session-state/<owner>` or `.../tasks` (`RESULT_LEASE_REFUSED`).
- **R9 (Tmux Namespace Separation)**: Owned seats use `seat-<wave>--<seat>`; long-lived services use `srv-*` and operator sessions use `arena-*` / `operator-*` (`protected_tmux_globs`) and are protected from reap.
- **R10 (Explicit Model Catalog Pinning)**: Multi-family CLI adapters must resolve models against their live catalog (`--list-models --format json`) and refuse `auto`/`default` (`MODEL_EXPLICIT_REQUIRED`, `MODEL_NOT_IN_LIVE_CATALOG`).

## 5. Patterns & Antipatterns Catalog (4 Core Patterns + 14 Measured Antipatterns)

| ID | Class | Mechanism / Failure Mode | Deterministic Contract / Remedy |
| :--- | :--- | :--- | :--- |
| `sealed-kit-in-cwd-copy` | Pattern | Copy every declared input into `<seat_dir>/inputs/` with `0700` dir & SHA-256 manifest. | Enforced by `pwos isolated-seat seal-kit`; guarantees identical reads across restricted adapters. |
| `capability-decoupled-multi-family-routing` | Pattern | Route by `(adapter_id, model_family, model_id)` rather than CLI binary count. | Enforced by `pwos isolated-seat route-inventory`; 2 binaries with 3 families achieve `full_cross_family`. |
| `zero-zombie-subshell-meta-publish` | Pattern | `remain-on-exit off` + subshell `( cli )` + atomic `seat.meta.json` rename. | Emitted by `plan-launch --emit-runner-script`; captures exit codes even under `set -e` / `exec`. |
| `lf-base64-ssh-stdin-transport` | Pattern | Encode multi-line remote commands as LF-only base64 piped over SSH stdin. | Immune to Windows CRLF (`pipefail`), shell metacharacters, and OpenSSH quote stripping. |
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
