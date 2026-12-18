---
name: pwos-deploy-v3
alias: deploy-v3
description: Cross-family adversarial verification contract (M1-M11) enforcing distinct composer, validator, and synthesizer families, locked policy keys, and ML-4 SHA-256 Review publishing.
category: cross-runtime-verification
tier: tier-3-high-order-lifecycle
paradigms:
  - distinct-family-triad
  - fail-closed-evidence
  - ml4-sha256-publish
---

# Patchwork-OS Cross-Family Deploy v3 Contract (pwos-deploy-v3)

## Overview

This generalized procedure specifies the M1-M11 cross-family task rendering, empirical response validation, restricted seat launch, and ML-4 SHA-256 verified Cockpit Review publication loop using strict `config < input < --set` precedence and fail-closed refusal codes.

## Invariants

- Composer, validator, and synthesizer families MUST be strictly distinct (`allow_self_validation: false`).
- Every task binds M1 operator verbatim intent, exact `base_revision`, and `task_sha256`; responses that omit or alter verbatim intent are refused.
- Evidence-bearing items (`M7`, `M8`, `M9`, `M11`) require concrete `file:line` observations, `command: ... => output` receipts, or explicit `not_run: <reason>` disclosures.
- All required structured groups (`3xPR`, `FRR`, `Field guide`) must contain substantive non-placeholder text; `TBD`/`TODO` placeholders cause exit code 2.
- Publishing to Cockpit Review requires ML-4 round-trip verification confirming every registered file SHA-256 matches local source bytes and `hash_mismatch` is `false`.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Render Bound Task Specification

Validate distinct family assignments and locked security keys, substitute template slots with task ID, role, lens, and base revision, append the M1 verbatim intent and M2-M11 response contract, and write the task file exclusively (`xb`) with its SHA-256 digest.

### Stage 2: Launch Restricted Worker Seat (Dry-Run First)

Preview the `POST /api/launch` payload in `--dry-run` mode (`family`, `model`, `effort`, `workspace`, `permission`), enforcing the hard refusal against `bypass` on `ssot-ro`. Execute only with explicit `--execute` and verify a non-empty `launch_id` receipt.

### Stage 3: Validate Adversarial Response Fail-Closed

Run `validate-response` against `response.md`, `task.md`, and `done.json`. Verify M1 verbatim match, full revision presence in M10, distinct family triad, substantive 3xPR/FRR/Field-guide entries, concrete evidence or `not_run:` reasons, and exact SHA-256/byte counts in `done.json`.

### Stage 4: Publish Structured Report and Close ML-4 Verification

Build a validated structured executive report, register report + response + verdict files to `/api/artifacts/register`, and immediately execute `GET /api/artifacts` ML-4 verification confirming zero hash mismatches and matching `producer_revision`.

## Artifacts and Verification Gates

- Rendered `task_<seat>.md` and `task_sha256` binding record.
- Validated `response.md` and `verdict.json` with `ok: true` and `violations: []`.
- Launch dry-run plan and optional live `launch_id` receipt.
- ML-4 publish verification receipt (`verified: true`, matching per-file SHA-256 hashes).

## Hard Boundaries

- Never permit a runtime family to validate its own output under `allow_self_validation: false`.
- Never override security-locked config keys via `--input-json` or `--set`.
- Never mark an unexecuted check as passed; always disclose `not_run: <specific reason>`.
