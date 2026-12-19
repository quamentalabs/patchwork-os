---
name: pwos-cockpit-cmd
alias: cockpit-cmd
description: Single-entry loopback Cockpit v2 control plane (entry launcher plus runtime skeleton) with singleton PID/host guard, fail-closed live-pane worktree guard, pull-only hash-chained mailbox, surface SSoT, 5-axis Quarry radar over SSE and a cross-OS keybinding contract.
category: operations-and-control-plane
tier: tier-1-execution-gate
paradigms:
  - loopback-only
  - singleton-ownership
  - pull-only-mailbox
  - fail-closed-ownership
  - windowless-direct-v1
---

# Patchwork-OS Cockpit v2 Control Plane (pwos-cockpit-cmd)

## Overview

This generalized procedure governs starting, inspecting and stopping a loopback-only Cockpit v2 control plane and its optional SSH port-forward tunnel from one entry command, and operating the runtime skeleton behind it without disturbing running terminal multiplexer sessions.

Two modules carry the procedure:

- `patchwork_os.cockpit_entry` (config `config/cockpit_entry.example.json`, `--config` required): environment and route detection, `--dry-run` launcher plan and `--status` health probe; live start, restart, shutdown and tunnel lifecycle are refused with `EXECUTION_NOT_BOUND_IN_SKELETON` until a host transport is bound.
- `patchwork_os.cockpit_v2_runtime` (config `config/cockpit_v2.example.json`, asset `assets/cockpit_v2.html`): loopback HTTP and SSE server, request guards, pull-only mailbox (`bus.jsonl`), live-pane worktree ownership guard, surface registry, Quarry 5-axis ROI radar with two-phase choice recording (`choices.jsonl`, `decisions.jsonl`), keybinding contract and hybrid DOM plus visual verification helper.

## Invariants

- All configuration resolves strictly in precedence order: `config-json < input-json < --set key=value`; `security_locked_keys` (including `allowed_hosts`, `authority` and `csp_policy`) refuse override with exit code 2.
- Listeners bind strictly to loopback (`127.0.0.1`, `localhost` or `::1`); any other bind host is refused with `NON_LOOPBACK_BIND_REFUSED`.
- Every request passes the guards in a fixed order: Host, body size, Origin, Fetch-Site, authentication, CSRF. A duplicated header counts as absent. Every POST body is checked against a closed schema (`UNKNOWN_KEY`, `MISSING_KEY`, `WRONG_TYPE`; a boolean never counts as an integer).
- The page runs exactly one inline script and the Content-Security-Policy names its SHA-256; the page references zero external assets.
- The mailbox is pull-only: GET routes never write, never type into a pane and never start a process. Every write is a SHA-256 hash-chained ledger row (genesis is 64 zeros) that is fsynced and read back.
- A worktree is reclaimed only when it is provably owned, clean and unoccupied. An unknown pane inventory, an unresolvable pane directory or a failing git probe yields `check_failed`; a pane inside the tree yields `live_pane_refused`. The pane inventory is re-read immediately before deletion.
- Quarry scores are validated with decimal arithmetic against the configured axes and weights; clicking an option only elevates it, and only the explicit Record action writes a choice row and a decision row.
- Process termination targets ONLY verified Cockpit server and matching `-N -L` SSH tunnel PIDs; operator and agent terminal sessions are never touched.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Resolve Configuration and Host Route

Load the SSoT config JSON, optional input JSON and explicit `--set` overrides. Run `python -m patchwork_os.cockpit_v2_runtime --config-json config/cockpit_v2.example.json plan` to print the effective configuration with zero side effects, and `python -m patchwork_os.cockpit_entry --config config/cockpit_entry.example.json --dry-run` to print the launcher plan (the launcher always requires `--config`; `--input` and repeatable `--set` layer on top). Detect whether execution runs locally, over SSH, or from a workstation that needs a loopback tunnel.

### Stage 2: Audit Singleton Lock, Ports and Ledgers

Probe `/api/health` on the configured loopback port and compare listener PIDs and command lines against the state directory lock record. Refuse with `PORT_HELD_BY_FOREIGN_SERVICE` or `DUPLICATE_PORT_LISTENERS` instead of terminating unowned listeners. The runtime refuses to start on a corrupt ledger (`LEDGER_CORRUPT`); a torn tail is quarantined and replaced by a chained repair row.

After deployment, call `stamp_deploy_version(state_dir)` to atomically write `.deploy-version.json`. The default revision fingerprints the installed package modules and cockpit page. For an explicit release identifier, supply the same hexadecimal revision to the writer and to `running_revision` at startup. Check `verify_deploy_stamp` against the running revision. A valid mismatch sets `restart_required`. Missing or invalid stamps leave `deploy_stamp_ok` false and require inspection.

### Stage 3: Start Server and Bootstrap the Operator Session

Start the runtime with `serve --print-bootstrap`. The bearer token lives only in a mode 0600 file in the state directory; the single-use bootstrap URL (`/auth?code=...`) sets an HttpOnly SameSite=Strict session cookie, and the page receives its CSRF value through a meta tag. Agent sessions receive per-session bus tokens and may only use mailbox routes.

### Stage 4: Operate Surfaces, Mailbox and Quarry

Drive the single visible surface through the reducer actions `open-live`, `mark-ended`, `open-replay`, `set-width` and `close`. Exchange mailbox messages with idempotent keys; expect `LOOP_DEPTH`, `THREAD_FROZEN`, `RATE_LIMITED` and `INBOX_FULL` as protective refusals rather than errors to retry. Propose Quarry option sets whose `computed.score` equals the weighted facet sum, consume the radar from `/api/stream/events`, and record a choice with `question_id`, `option_id` and `feed_sha256`.

Read `stamp_status` and `launch_capacity` from `/api/state` or the event stream. Capacity compares live unexpired sessions excluding the operator with `launch_capacity.max_sessions`. The count grants no launch authority. Early POST refusals drain unread bytes within `server.post_drain` byte and time limits before closing.

### Stage 5: Verify and Shut Down Scoped

Run `selftest` for a real loopback roundtrip receipt (health, foreign Host refusal, unauthenticated and origin-less POST refusals, authorized POST, Quarry proposal, SSE snapshot, CSP script hash). Reclaim session worktrees only through the guarded executor. Shut down the server you started with `serve` by interrupting that process; `selftest` stops its own ephemeral server. The reference launcher implements only `--dry-run` (plan) and `--status` (loopback health probe, exit 1 when unhealthy); `--shutdown`, `--shutdown --tunnel-only`, `--restart` and a plain start return `EXECUTION_NOT_BOUND_IN_SKELETON` (exit 2) until a host transport is bound, so never report a launcher shutdown or port closure from this skeleton without an observed `--status` probe.

## Artifacts and Verification Gates

- Effective configuration digest (`effective_sha256`) from `plan` and the launcher `--dry-run` JSON receipt.
- `selftest` JSON receipt with every check `ok: true` and the ledger verification result.
- `bus.jsonl`, `choices.jsonl` and `decisions.jsonl` verifying end to end (`HashChainLedger.verify()` returns `ok: true`).
- Worktree reclaim receipt naming exactly one status: `pruned_clean`, `preserved_dirty`, `unowned_skipped`, `live_pane_refused`, `check_failed`, `prune_failed` or `not_found`.
- Keymap table from `keymap --platform all` showing the same chords on every platform.
- Browser pixel verification (see pwos-hybrid-vla) before any claim about rendered layout; a DOM check alone is not a visual pass.

## Hard Boundaries

- Never store session cookies, bootstrap codes, bearer tokens or bus tokens inside committed files or plain receipts; the server keeps only digests.
- Never bind the Cockpit HTTP server to `0.0.0.0` or any non-loopback interface, and never load scripts, styles or fonts from a network origin.
- Never let a GET route mutate state, type into a pane or launch a process.
- Never delete a worktree when the pane inventory is unknown, when any pane directory cannot be resolved, or when any pane sits inside it.
- Never terminate a listener whose process tree and command line fail strict ownership verification.
