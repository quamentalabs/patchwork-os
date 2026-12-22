---
name: pwos-learn
alias: learn
description: All-aspect-agnostic, multi-runtime mirror-parity learning persistence workflow enforcing common-denominator byte budgets, portable frontmatter, index-edit prohibition, self-hashed proposals, and explicit approval gates.
category: learning-and-retirement
tier: tier-2-methodology-shim
paradigms:
  - workflow
  - mirror-parity-ssot
  - approval-gated-learning
---

# Patchwork-OS Cross-Runtime Learning Persistence (pwos-learn)

## Overview

Deterministic CLI (`pwos learn`, `src/patchwork_os/learn_engine.py`, `config/learn_engine.example.json`)
for classifying and persisting verified lessons, rules, skills, pattern documents, and deterministic
gates across all configured runtimes (`cc`, `kiro`, `codex`, `agy`, `muse`) without runtime-private drift.

## Invariants

- Common-denominator byte budgets are enforced fail-closed (`PROJECTION_OVER_BUDGET` > 18,000 B; `SKILL_OVER_BUDGET` > 16,384 B).
- Non-portable frontmatter that hides skills across runtimes is refused (`FRONTMATTER_VANISH_HAZARD`).
- Direct edits to index files such as `MEMORY.md` are forbidden (`INDEX_DIRECT_EDIT_FORBIDDEN`).
- Citing runtime-private manuals as cross-runtime SSoT is refused (`RUNTIME_SPECIFIC_SSOT_FORBIDDEN`).
- Default execution is proposal-only (`mutations_performed: false`); apply requires a digest-matched approval receipt.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Inspect Locked Learning Contract and Feedforward Patterns

Run `python -m patchwork_os learn --config-json config/learn_engine.example.json contract` to confirm locked budgets, runtimes, `pattern_extract_loop`, and `level_up_contract`. Supply `pattern_extract_input` (`samples` or `map_nodes`, or harvest repository maps via `pwos pattern-extract extract-repo-maps` and `synthesize-upgrades`) so `pwos learn` automatically invokes `pwos pattern-extract` (`extract_patterns`) and binds closed-loop feedforward attention features, archetypes, and 4-disposition synergy candidates to the receipt.

### Stage 2: Level-Up Triage and Candidate Classification

Run `python -m patchwork_os learn --config-json config/learn_engine.example.json --input-json <triage.json> level-up` to classify improvement work into `eliminate`, `automate`, `delegate`, or `defer` under the `max_candidates` cap (`3`). Then run `propose` with `evidence_ids` to validate destination classes (`rule`, `skill`, `pattern_doc`, `config_gate`), byte budgets, and frontmatter portability.

### Stage 3: Gate Mutation Behind Digest-Matched Operator Approval

Verify the operator approval receipt against `proposal_sha256` with `python -m patchwork_os learn --config-json config/learn_engine.example.json verify-approval --proposal <proposal.json> --approval <approval.json>`.

### Stage 4: Re-Sync Cross-Runtime Mirrors and Re-Verify Parity

Apply approved edits to canonical SSoT files only, synchronize resource and runtime mirrors, and confirm zero drift before closeout.

## Artifacts and Verification Gates

- Self-hashed `proposal_receipt.json` (`proposal_sha256: sha256:...`, `violations: []`).
- Verified `approval.json` digest match (`apply_authorized: true`).
- Post-apply resource-mirror and zero-hardcoding-lint clean receipts.

## Hard Boundaries

- Never mutate repository rules, skills, or index files without a digest-matched approval receipt.
- Never override `security_locked_keys` via `--input-json` or `--set`.
- Never persist an unverified lesson lacking bounded `evidence_ids`.
