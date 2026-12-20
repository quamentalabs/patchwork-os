---
name: pwos-isolated-seat-deploy
alias: isolated-seat-deploy
description: Single- and multi-machine WSL zero-context sealed-kit seat deployment procedure enforcing 0700 kit isolation, sanitized env, capability-decoupled multi-family routing, preimage edit proofs, and orphan-zero tmux closeout.
category: cross-runtime-verification
tier: tier-3-high-order-lifecycle
paradigms:
  - workflow
  - zero-context-sealed-kit
  - capability-decoupled-routing
---

# Patchwork-OS Isolated Seat WSL Deploy (pwos-isolated-seat-deploy)

## Overview

Deterministic procedure and CLI contract (`pwos isolated-seat`, `src/patchwork_os/isolated_seat.py`,
`config/isolated_seat.example.json`) for running zero-context, sealed-kit worker seats across
single-machine (`Windows <-> local WSL2`) and multi-machine (`host -> SSH -> remote Linux/WSL`)
topologies with single-family (`cc`) and multi-family (`kiro`, `custom_cli`) CLI adapters.

## Invariants

- Active sealed kits MUST reside on native Linux ext4/tmp (`0700`), never DrvFS (`/mnt/<drive>/...`, refused by `DRVFS_ACTIVE_KIT_FORBIDDEN`).
- All read-only inputs are copied directly inside `<seat_dir>/inputs/` with zero symlinks or parent-relative paths (`KIT_SYMLINK_FORBIDDEN`, `KIT_PATH_ESCAPE`).
- Read-only sealed kits refuse `--yolo`, `--dangerously-skip-permissions`, and `--trust-all-tools` (`BYPASS_ON_READONLY_REFUSED`).
- Multi-family adapters (`kiro`) require an explicit model validated against live `--list-models --format json` (`MODEL_EXPLICIT_REQUIRED`).
- Completion requires `answer_sha256 != answer_preimage_sha256`, untouched `readonly_input` digests, unchanged parent repository status, and zero orphan tmux sessions.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Route Capabilities and Verify Topology

Run `python -m patchwork_os isolated-seat --config-json config/isolated_seat.example.json route-inventory --inventory-json <inv.json>` to confirm distinct model-family separation (`composer != validator != synthesizer`) independent of CLI binary count.

### Stage 2: Materialize 0700 Sealed Kit Inside Native Linux Arena

Copy `charge.md`, preimage-seeded `task_result.md`, and all read-only input files directly inside `<seat_dir>/inputs/`, emit `kit_manifest.json` with SHA-256 digests, and refuse forbidden markers (`.git`, `.env`, private keys).

### Stage 3: Render Sanitized Launch Plan and Detached Zero-Zombie Runner

Run `python -m patchwork_os isolated-seat --config-json config/isolated_seat.example.json plan-launch --wave-id <wave> --seat-id <seat> --adapter <cc|kiro> --model <explicit>` to emit the `env -u` sanitized argv, LF-only base64 SSH or `wsl.exe -e` transport, and `remain-on-exit off` tmux wrapper.

### Stage 4: Verify Post-Run Contamination, Residue, and Orphan-Zero Closeout

Validate `task_result.md` against `answer_preimage_sha256`, verify all `readonly_input` hashes and parent repo status, run `render-residue-probe`, and reap only owned `seat-*` tmux sessions while protecting `srv-*`, `arena-*`, and `operator-*`.

## Artifacts and Verification Gates

- `kit_manifest.json` with `manifest_sha256` and `answer_preimage_sha256`.
- Dry-run launch plan JSON with `runner_script_sha256` and exact `=seat-<wave>--<seat>` tmux targets.
- Post-run contamination/edit verification receipt (`ok: true`, `violations: []`) and residue probe output.
- Full architecture reference: `docs/architecture/isolated-seat-wsl-deploy.md`.

## Hard Boundaries

- Never place active isolated-seat kits on DrvFS or pass POSIX `/mnt/` paths to Windows PE binaries.
- Never allow a parent session to claim child task lease prefixes (`RESULT_LEASE_REFUSED`).
- Never permit a runtime family to validate its own work (`allow_self_validation: false`).
