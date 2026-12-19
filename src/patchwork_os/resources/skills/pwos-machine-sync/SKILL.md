---
name: pwos-machine-sync
alias: machine-sync
description: OS and machine agnostic 5-runtime parity audit and dry-run-first sync of host-rule blocks, statusline/HUD settings, hooks, skills and MCP catalogs from one neutral source.
category: operations-and-control-plane
tier: tier-1-execution-gate
paradigms:
  - single-source-of-truth
  - dry-run-first
  - config-json-input-json-set
---

# Patchwork-OS Machine Sync (pwos-machine-sync)

## Overview

This procedure keeps five agent runtimes (`cc`, `codex`, `agy`, `kiro`, `muse`) in parity with one neutral source per surface, on any operating system and any machine. The engine is `patchwork_os.machine_sync` (`pwos machine-sync`), configured by `config/machine_sync.example.json` plus an input-json overlay that names the real runtime locations of the current machine.

## Invariants

- Configuration resolves in the order `config-json < input-json < --set key=value`; at most `max_manual_overrides` `--set` flags are accepted.
- `authority`, `runtimes`, `forbid_external_push` and `allowed_subcommands` are security-locked; an overlay that touches them exits 2 with `LOCKED_KEY_OVERRIDE_REFUSED`.
- Every local write location is a template (`~/...` or `{repo_root}/...`); an absolute host path in config is refused with `ABSOLUTE_PATH_REFUSED`, so no machine name or user directory is ever committed.
- Only the text between the `PWOS-HOST-RULES` markers is managed; a file without markers is `refuse_unmanaged`, a file with broken markers is `refuse_malformed`, and operator text outside the block is preserved byte for byte.
- MCP parity compares command, arguments and environment key names only; secret values are never read into a report and never overwritten.
- A surface that cannot be measured is reported as `not_run` with `blocked_by`, never as in sync. Completeness is counted per active surface and per runtime (`measurement.complete`, `measurement.not_measured`); any unmeasured entry makes the top-level `parity_status` `not_measured` and `verify-parity` exit 1.
- The active `surfaces` list is the one scope for `resolve-plan`, `audit`, `verify-parity` and `sync`: an inactive surface is neither read, compared nor planned, and an unknown surface name is refused with `SURFACE_UNKNOWN`.
- Host-rule splicing works on raw bytes: CRLF, LF and mixed line endings outside the managed block are preserved, the block is written with the line ending it already uses, and a second `sync` plans only `unchanged`.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Resolve the Plan

Run `pwos machine-sync --config-json config/machine_sync.example.json --input-json <machine.json> resolve-plan` to print the runtimes and surfaces that will be compared. List primary and secondary skill roots under `runtime_targets.<runtime>.skills` to audit both. For a POSIX hook projection, supply `target_root` and a single executable as `interpreter_override`. POSIX normalization and quoting keep destination paths independent of the rendering host.

### Stage 2: Audit Drift Read-Only

Run `audit` (always exit 0) or `verify-parity` (exit 0 only when `parity_status` is `in_sync`; exit 1 on drift or on any unmeasured surface or runtime). Read `drift_reasons` (`host_rules:PROJECTION_ABSENT:<rt>`, `statusline_drift:<rt>:<keys>`, `hooks:PROJECTION_DRIFT:<rt>`, `skills:<rt>:missing=<n>`, `mcp:PROJECTION_DRIFT:<rt>`) and the host-rule coverage findings.

### Stage 3: Dry-Run the Sync

Run `sync` without `--set execute=true` and review every planned action (`create`, `replace`, `unchanged`, `refuse_unmanaged`, `refuse_malformed`). To adopt management in an existing instruction file, copy the markers from `templates/host-rules.example.md`; text outside them stays the owner's. Machine sync reports skill drift. To copy skills, set `runtime_skill_mirrors` in a resource mirror overlay to a map of families to destination lists. Preview `pwos resource-mirror --config-json config/resource_mirror.example.json --input-json FILE sync` before adding `--set execute=true`. Same-file aliases are preserved, unrelated links and junctions block writes, and runtime-only files are retained.

### Stage 4: Execute, Back Up and Re-Verify

Run `sync --set execute=true`. Each write keeps a `.bak-<utc>` copy and lands through a temp file and atomic replace. Re-run `verify-parity` and record the receipt digest; a second `sync` must plan only `unchanged` actions.

## Artifacts and Verification Gates

- JSON receipt with `config_sha256`, `os_name`, per-surface results and `receipt_sha256`.
- `verify-parity` exit code 0 after sync, with `measurement.complete: true` for every active surface and runtime.
- `tests/test_machine_sync.py` covering templates, block splicing, MCP normalization, sync roundtrip and refusals.

## Hard Boundaries

- Never commit a machine-specific location; keep it in an untracked input-json overlay.
- Never push, publish or copy outside the declared runtime targets.
- Never write a hook registration or MCP environment value that the neutral source does not declare.
