---
name: pwos-pattern-extract
alias: pattern-extract
description: All-aspect-agnostic 5-runtime compaction continuity, canonical CLI anti-reinvention guard, and DB-incremental frozen-centroid pattern and multi-map overlay extractor for closed-loop self-evolution.
category: learning-and-retirement
tier: tier-2-methodology-shim
paradigms:
  - workflow
  - mirror-parity-ssot
  - closed-loop-pattern-extraction
---

# Patchwork-OS Pattern Extract and Continuity (pwos-pattern-extract)

## Overview

Deterministic pure-stdlib CLI (`pwos pattern-extract`, `src/patchwork_os/pattern_extract.py`, `config/pattern_extract.example.json`)
providing 5-runtime compact-epoch session continuity, PreToolUse anti-reinvention guarding across all runtime tool-arg casings,
and DB-incremental frozen-centroid 4-archetype extraction across session logs and universal multi-map graphs.

## Invariants

- All five configured runtimes (`claude`, `codex`, `agy`, `kiro`, `muse`) share one compact-epoch continuity contract (300 chars default; 1050 chars when `compact_epoch > 0`).
- Ad-hoc scratch Python scripts duplicating a registered canonical CLI are refused fail-closed (`CANONICAL_CLI_REINVENTION_REFUSED`, exit `1`).
- Incremental SQLite ingestion keys by `(domain, source_name, item_id, content_sha256)` and preserves `first_seen_utc` on unchanged skips.
- Normalization and K-means centroids are fitted strictly on chronological training rows and frozen at validation and inference time.
- `security_locked_keys` cannot be overridden by `--input-json` or `--set` (`LOCKED_KEY_OVERRIDE_REFUSED`, exit `2`).

## Skeleton Procedure (Ordered Stages)

### Stage 1: Inspect Locked Pattern Contract

Run `python -m patchwork_os pattern-extract --config-json config/pattern_extract.example.json contract` to verify runtime coverage, canonical CLI count, and map feature dimensions.

### Stage 2: Verify 5-Runtime Compact-Epoch Continuity

Run `python -m patchwork_os pattern-extract --config-json config/pattern_extract.example.json --input-json <session.json> check-continuity` to confirm budget elevation, recent commits, and canonical CLI catalog inclusion after compaction.

### Stage 3: Enforce Canonical CLI Anti-Reinvention Guard

Run `python -m patchwork_os pattern-extract --config-json config/pattern_extract.example.json --input-json <tool_event.json> check-cli-guard` before ad-hoc scratch script creation so duplicate implementations redirect to the canonical CLI entrypoint.

### Stage 4: Run Incremental Frozen-Centroid Pattern and Multi-Map Extraction

Run `python -m patchwork_os pattern-extract --config-json config/pattern_extract.example.json --input-json <samples_or_maps.json> extract` to compute 4 frozen archetypes, feature attention weights, and cross-map bridges feeding `pwos learn` and `pwos self-evolution`.

## Artifacts and Verification Gates

- Deterministic JSON receipts for `contract`, `check-continuity`, `check-cli-guard`, and `extract`.
- Incremental SQLite state proving `inserted_new == 0` and unchanged `first_seen_utc` on identical re-runs.
- Resource-mirror and zero-hardcoding-lint clean verification.

## Hard Boundaries

- Never override `security_locked_keys` via `--input-json` or `--set`.
- Never require third-party runtime dependencies in the pure-stdlib core.
- Never claim runtime acceptance from static extraction without separate empirical execution evidence.
