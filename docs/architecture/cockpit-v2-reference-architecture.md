# Patchwork-OS Cockpit v2 Reference-Code-Architecture (Clean-Room)

This document specifies the clean-room reference-code-architecture for a loopback-only Cockpit v2 control plane, interactive multi-session terminal, sidecar decision and review UI, inter-session mailbox, and companion skill skeletons under Apache-2.0 discipline. All hosts, paths, tokens, and model catalogs use neutral `example-*` and `sample-*` placeholders.

## 0. System Topology Overview

```mermaid
flowchart TD
  CLI["Entry Launcher (pwos-cockpit-cmd)"] --> GUARD["Singleton & Port Audit"]
  GUARD --> SRV["Loopback Server (127.0.0.1)"]
  GUARD --> TUN["Optional SSH -N -L Tunnel"]
  SRV --> AUTH["Auth: One-Time Code & CSRF"]
  SRV --> SUP["Supervisor Tick (tmux + stats)"]
  SRV --> UI["3-Zone Cockpit Web UI"]
  UI --> LEFT["Left Sidecar: Explorer/Review/Bus"]
  UI --> BOT["Bottom-to-Top ROI SVG Visualizer"]
  UI --> RIGHT["Right Column: Launch + xterm.js"]
  SRV --> BUS["Pull-Only MsgBus (0600 tokens)"]
  SRV --> ART["Artifact Store (ML-4 SHA-256)"]
  SRV --> DEC["Closed-Loop Decisions (SSE)"]
```

---

## 1. Domain (a): Single-Entry-Point Background Server and SSH Loopback Tunnel

### Core Design Principles
- **Config Precedence**: `config-json < input-json < --set key=value`. Security-locked keys (`schema_version`, `kind`, `security_locked_keys`, `allowed_hosts`) refuse override with exit code `2`.
- **Loopback-Only Binding**: `allowed_hosts` restricts listening and client probes strictly to `127.0.0.1` and `localhost`. Non-loopback host strings fail closed (`NON_LOOPBACK_REFUSED`).
- **Environment and Route Detection**: Automatically detects local execution (`local_target`), SSH shell on target (`target_over_ssh`), or remote workstation (`remote_ssh_tunnel`) without hardcoding IPs (resolving SSH aliases via `ssh -G`).
- **Lifecycle Verbs**:
  - `start` (default): probes `/api/health`, starts server daemon if down, starts detached `-N -L <host>:<port>:127.0.0.1:<port>` SSH loopback tunnel if remote, mints single-use bootstrap URL, and optionally opens a dedicated browser app window.
  - `status`: read-only `/api/health` probe plus environment and config digest report.
  - `restart`: clean scoped `shutdown` followed by `start`.
  - `shutdown` (`--tunnel-only` optional): terminates ONLY verified Cockpit server and matching SSH tunnel PIDs; never touches operator or agent `tmux` sessions.
  - `--dry-run`: prints resolved route, config SHA-256, and planned actions with zero side effects.

### Singleton PID/Host Guard and Duplicate Port Audit
1. **Lock File and Service Identity**: Records `{pid, host, port, state_dir, service_identity_sha256}` in `<state_dir>/.cockpit_daemon.lock`.
2. **Duplicate and Foreign Port Audit**:
   - Before spawning or stopping, probes `/api/health` and inspects listener PIDs bound to `(host, port)`.
   - Foreign listeners fail closed with `PORT_HELD_BY_FOREIGN_SERVICE` (exit `1`) and stay untouched.
   - Multiple listeners on the same host/port fail closed with `DUPLICATE_PORT_LISTENERS`.
3. **Strict Process Cmdline Matchers**:
   - `is_server_cmdline(cmdline, port)` requires the configured server module, `serve`, and `--port <port>` tokens.
   - `is_tunnel_cmdline(cmdline, host, port, ssh_target)` requires `ssh`/`ssh.exe`, `-N`, exact `-L <host>:<port>:127.0.0.1:<port>`, and matching destination target.
4. **Windowless Process Spawning**: Direct executable `argv` array, `shell=False`, `stdin=subprocess.DEVNULL`, `CREATE_NO_WINDOW` on Windows, `start_new_session=True` on POSIX.

### Loopback Authentication Surface
- **Headless API**: `Authorization: Bearer <token>` read from `0600` `<state_dir>/token`.
- **Browser Bootstrap**: Single-use `/auth?code=<24B>` exchanged for `HttpOnly; SameSite=Strict` session cookie plus CSRF cookie checked via `X-PWOS-CSRF` header on every POST.
- **Opt-In Trusted Loopback**: Optional `auth.mode = "trusted_loopback"` mints browser session cookies only on direct top-level loopback document navigation (`Sec-Fetch-Site: none|same-origin`, `Sec-Fetch-Mode: navigate`, `Sec-Fetch-Dest: document`).

---

## 2. Domain (b): Sidecar Expand/Collapse Panels and ROI Decision Visualizer

### 3-Zone Responsive Layout Contract
- **Top Header (`#topbar`)**: Brand status badge, Cardinal Anchor Banner, and 6-slot KPI strip (`TOTAL NODES`, `RESOLVED EDGES`, `GRAPH PROVENANCE`, `PANES`, `ALERTS`, `PLANE: READ ONLY | DRIVING`).
- **Left Vertical Rail (`#side-tabs`) and Overlay Sidecar (`#side-pane`)**:
  - 5 tabs: `Explorer`, `Review`, `HUD`, `Pointers`, and `Bus Inbox` (live unread badge).
  - Horizontal Expand/Collapse toggle operates inside the map stage without disturbing right terminal column width.
  - **Safe Escape Ownership**: Capture-phase `Escape` collapses the expanded sidecar ONLY when Quarry is not elevated and focus is NOT inside `<input>`, `<textarea>`, `<select>`, `contentEditable`, or `#term`/`.xterm`.
- **Bottom-to-Top 2-Phase Quarry ROI Decision Visualizer (`#quarry`)**:
  - **Phase 1 (Docked Strip)**: Compact candidate cards displaying tier, star strength, score, delta vs leader, and facets without recording on card click.
  - **Phase 2 (Elevated Focus Stage)**: Clicking a card elevates `#quarry` with an atomic Attention-Recovery Rail, sticky `Back / Hold (Esc)` button, pure-DOM native SVG Score Gauge + 5-Axis Radar + Weighted ROI Stacked Bar + Diverging Delta Bars (all strokes `>= #4A4A4A`), 2x3 trade-off tiles, and 5-axis evidence matrix.
  - **Auto-Collapse After Record**: `POST /api/quarry/select` commits to an append-only hash-chained ledger and collapses back to docked state.
- **Right Draggable Terminal Column (`#drawer` + `#splitter`)**:
  - Pointer and keyboard draggable splitter storing presentation width only in versioned browser storage (never secrets or server state).

---

## 3. Domain (c): Embedded `xterm.js` Terminal and Restricted Launch Panel

### Live PTY Streaming and Dynamic Sizing
- **SSE Terminal Stream (`/api/stream/terminal?pane=<id>`)**: Emits `size`, `frame`, `message`, `backlog_exceeded`, and `end`.
- **Dynamic `ResizeObserver` and `FitAddon` Policy**:
  - Observed (foreign) panes strictly call `fitFont()` on the client without altering foreign tmux geometry.
  - Cockpit-owned (launched) panes debounce `proposeSize()` and dispatch `POST /api/resize` clamped to `[min_cols..max_cols, min_rows..max_rows]`.
- **Query Muting (`muteQueries`)**: Swallows CSI/DCS/OSC device, cursor, and color queries so mirrored xterm never echoes stray escapes during Drive mode.
- **`.cast` Replay Scrubber**: Replays recorded casts offline bounded by `limits.max_cast_bytes` (`413 CAST_TOO_LARGE`).

### Read-Only Default and Per-Tab Drive Lease
- Every pane opens Read-Only (`aria-pressed="true"`, dim cursor).
- Clicking the single Read-Only toggle posts `/api/panes/{pane}/control` to acquire a single-owner in-memory Drive lease with idle countdown.
- Keystrokes flow through `POST /api/keys` in UTF-8-safe batches where Enter (`\r`) ALWAYS travels alone.

### Restricted Launch Panel (`family x model x effort x workspace x permission`)
- Browser never sends raw `argv`, shell strings, `cwd`, or arbitrary environment variables.
- Validates family, model (listed or regex-checked custom), effort, workspace (`worktree` CoW vs `work-ro` SSoT RO), and 3-tier permission (`standard`, `workspace_auto`, `bypass`).
- **Hard Guard**: `workspace == "work-ro"` plus `permission == "bypass"` is unconditionally refused (`PERMISSION_REFUSED_ON_WORK_RO`).
- **End and Reclaim**: Terminates ONLY cockpit-owned sessions, prunes clean worktrees, and preserves dirty worktrees (`preserved_dirty`).

---

## 4. Domain (d): Inter-Session Bus, ML-4 Artifact Review, and Decision Stream

### Inter-Session Pull-Only Bus (`msgbus`)
- Provisioned per launched session as an `0600` token file inside `0700` `<state_dir>/bus_tokens/` with non-renewable TTL persisted in the launch ledger.
- Pull-only HTTP API (`GET /api/bus/sessions`, `GET /api/bus/inbox`, `POST /api/bus/send`, `POST /api/bus/ack`) backed by hash-chained `bus.jsonl`. Never types into any pane.

### Review and Artifact ML-4 SHA-256 Verified Registration
- Confined `.state/artifacts/<run_id>/` reads via root-confined `O_NOFOLLOW` descriptor walks and per-run exclusive locks (`409 RUN_LOCKED`).
- Two-stage ML-4 publish: `POST /api/artifacts/register` writes payloads then `manifest.json` with `manifest_sha256`, followed by `GET /api/artifacts` verification asserting `hash_mismatch == false` and per-file SHA-256 equality.
- Structured `pwos-report-v1` visual dashboard and safe literal-HTML Markdown preview; revision- and manifest-bound `Approve`/`Reject` verdicts auto-stale on `hash_mismatch`.

### Event-Driven Closed-Loop Decision Capture
- Unifies `artifact_verdict` and `quarry_choice` in monotonic, hash-chained, crash-recoverable `decisions.jsonl`.
- Exposes `GET /api/decisions` and blocking SSE `GET /api/stream/decisions` with `Last-Event-ID` resume and periodic heartbeats.

---

## 5. Domain (e): Companion Skill Skeletons

| Canonical Skill | Core Responsibility |
| :--- | :--- |
| `pwos-cockpit-cmd` | Single-entry loopback Cockpit server and SSH tunnel lifecycle with singleton/port guard |
| `pwos-domain-cmd` | Content-addressed immutable snapshot history, monotonic `latest.json`, `FOREIGN_HOST_PID_RECORD` preservation, pre-action receipt gate, loopback viewer |
| `pwos-artifact-render` | Standalone silent offline HTML visual brief renderer (`config < input < --set`), Attention-Recovery Rail, offline native SVG ROI comparator |
| `pwos-deploy-v3` | Cross-family (`composer != validator != synthesizer`) M1-M11 validation, locked policy keys, and ML-4 SHA-256 Review publish |

---

## 6. Honest Verification Boundary
- Reference modules and contract tests are verified locally via `pytest`.
- Live external vendor CLI launches, remote SSH tunnels on operator hardware, and public repository pushes remain `not_run` until separately verified and explicitly approved.
