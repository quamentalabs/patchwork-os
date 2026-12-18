---
name: pwos-correct
alias: correct
description: Turn a recurring mistake class into the highest deterministic enforcement tier available, using the zero-hardcoding and runtime-prefixed hook sprawl lint, and prove the check kills the historical defect.
category: governance-and-verification
tier: tier-2-methodology-shim
paradigms:
  - prevent-before-cleanup
  - deterministic-enforcement
  - mutation-proof
---

# Patchwork-OS Correction Procedure (pwos-correct)

## Overview

This procedure converts repeated mistakes into enforcement instead of reminders. Its bundled check is `patchwork_os.zero_hardcoding_lint` (`pwos zero-hardcoding-lint`), which reports absolute host paths, non-loopback endpoints, e-mail literals, secret-shaped assignments, skeleton CLIs missing the three configuration layers or bypassing the one canonical resolver (`HC006_CLI_RESOLVER_BYPASS`), runtime-prefixed hook copies, and an incomplete scan scope (a missing or empty required root, or zero files scanned, is a finding rather than a clean pass).

## Invariants

- A mistake class qualifies after two observed occurrences or one operator correction.
- Enforcement uses the highest tier that can hold the invariant: architecture and single source of truth first, then a lint or hook with an actionable message, then a behavioral test, and prose only as a last resort with its enforcement status stated.
- Every suppression names a reason: a config `allow` entry or an inline `pwos: allow-hardcode HCxxx <reason>` pragma; a reasonless suppression is itself a finding.
- New cases are prevented before old cases are cleaned up.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Mine the Mistake Class

Collect occurrences from history, reverts, receipts and review notes. Record each with a file and line or a commit identifier.

### Stage 2: Choose the Enforcement Tier

State why a higher tier cannot hold the invariant before choosing a lower one. Prefer removing a duplicated or runtime-prefixed copy over adding a rule that polices it.

### Stage 3: Encode and Wire the Check

Extend `config/zero_hardcoding_lint.example.json` or the lint rules, then run `pwos zero-hardcoding-lint --config-json config/zero_hardcoding_lint.example.json all` (exit 0 clean, 1 findings, 2 refused config).

### Stage 4: Prove the Kill

Reintroduce the historical defect in a test fixture and show the check fails RED on it, then GREEN on the fix. Keep the fixture as a regression test.

## Artifacts and Verification Gates

- Mistake class record with occurrences, chosen tier and rationale.
- Lint receipt with zero findings on the repository and a failing fixture that reproduces the historical defect.
- `tests/test_zero_hardcoding_lint.py` and the repository-wide lint test.

## Hard Boundaries

- Never silence a finding without a written reason.
- Never weaken an existing gate to make a new change pass.
- Never claim a class is closed without the RED fixture that proves the check catches it.
