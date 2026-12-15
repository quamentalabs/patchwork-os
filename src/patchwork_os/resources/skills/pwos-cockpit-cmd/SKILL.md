---
name: pwos-cockpit-cmd
alias: cockpit-cmd
description: Single-entry loopback Cockpit server and SSH tunnel lifecycle with singleton PID/host guard and Read-Only default terminal control.
category: operations-and-control-plane
tier: tier-1-execution-gate
paradigms:
  - loopback-only
  - singleton-ownership
  - windowless-direct-v1
---

# Patchwork-OS Cockpit Entry Launcher (pwos-cockpit-cmd)

## Overview

This generalized procedure governs starting, inspecting, restarting, and cleanly stopping a loopback-only Cockpit v2 control plane and its optional remote SSH port-forward tunnel from a single entry command without disturbing running terminal multiplexer sessions.

## Invariants

- All configuration resolves strictly in precedence order: `config-json < input-json < --set key=value`.
- Security-locked keys (`schema_version`, `kind`, `security_locked_keys`, `allowed_hosts`) refuse override with exit code 2.
- Listeners and probes bind strictly to loopback (`127.0.0.1` or `localhost`); non-loopback hosts are refused fail-closed.
- Process termination targets ONLY verified Cockpit server and matching `-N -L` SSH tunnel PIDs; operator and agent `tmux` sessions are never touched.
- Browser terminals open in Read-Only mode by default and require an explicit click to acquire a single-owner Drive lease.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Resolve Configuration and Host Route

Load the SSoT config JSON, optional input JSON, and explicit `--set` overrides. Detect whether execution runs locally on the target host, over SSH, or from a remote workstation requiring a loopback SSH tunnel. Support `--dry-run` before any side effect.

### Stage 2: Audit Singleton Lock and Duplicate Ports

Probe `/api/health` on the configured loopback port and compare listener PIDs and command lines against the state directory lock record. Refuse with `PORT_HELD_BY_FOREIGN_SERVICE` or `DUPLICATE_PORT_LISTENERS` instead of terminating unowned listeners.

### Stage 3: Start Server, Optional Tunnel, and Single-Use Auth Bootstrap

Ensure the background Cockpit server is healthy, spawn a detached windowless `-N -L` SSH tunnel when operating remotely, mint a single-use bootstrap URL (`POST /api/auth/code`), and optionally launch a dedicated browser app window.

### Stage 4: Operate Sidecars, Terminal, and Scoped Shutdown

Inspect Explorer, Review, HUD, Pointers, and Bus Inbox sidecars, exercise Read-Only to Drive toggles or Quarry ROI visualizations, and execute `--shutdown` (or `--shutdown --tunnel-only`) verifying local port closure while leaving terminal sessions alive.

## Artifacts and Verification Gates

- Entry configuration digest (`config_sha256`) and `--dry-run` JSON plan receipt.
- `/api/health` JSON response (`status: ok`) and singleton ownership proof.
- Scoped shutdown receipt confirming `local_down: true` and zero unowned processes terminated.
- Browser pixel verification screenshot when making claims about rendered UI layout.

## Hard Boundaries

- Never store plain session cookies, bootstrap codes, or bearer tokens inside committed files or plain receipts.
- Never bind the Cockpit HTTP server to `0.0.0.0` or any non-loopback interface.
- Never terminate a listener whose process tree and command line fail strict ownership verification.
