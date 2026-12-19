---
name: pwos-self-evolution
alias: self-evolution
description: Bounded self-evolution loop that validates evidence packets, executes only config-declared runners, issues bound receipts, keeps RuntimeAcceptance and LearningAcceptance separate and returns an eligibility verdict.
category: learning-and-retirement
tier: tier-2-methodology-shim
paradigms:
  - evidence-before-claims
  - frr-verification
  - closed-loop-return
---

# Patchwork-OS Self-Evolution Loop (pwos-self-evolution)

## Overview

This procedure closes one learning round with `patchwork_os.self_evolution_loop` (`pwos self-evolution`). A caller supplies an evidence packet; the loop validates it, runs a runner declared in the config layer, binds the resulting receipt to the packet digest in a hash-chained ledger, and reports RuntimeAcceptance and LearningAcceptance as two independent states (`verified`, `blocked`, `not_run`).

## Invariants

- A packet that claims `runtime_acceptance.status: verified` is refused with `RUNTIME_SELF_ASSERT_REFUSED`; only an executed runner receipt can verify runtime.
- Runners live only in the security-locked `runners` key, so input-json and `--set` can never add or change a command.
- Every `not_run` carries a concrete reason naming the missing input; empty reasons are refused.
- FRR is exactly Forward, Reverse and Roundtrip; when absent it is derived from RED/GREEN, sourced claims and the consumer exercise.
- LearningAcceptance never upgrades RuntimeAcceptance, and retrieved past events are guidance, never authority.
- LearningAcceptance is computed once from the validated packet by the engine, never copied from the packet's own claim; the same value is written to the ledger, returned, shown by `report` and gated by `qualify` (`LEARNING_NOT_VERIFIED`). Ledger rows are re-judged from their stored packet, so a row whose packet has no lessons never reads as verified.
- The requested mode can only escalate (`green` to `yellow` to `red`), never relax.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Validate the Packet

Run `validate` with the packet under the `packet` key of an input-json file. Fix every refusal code before continuing.

### Stage 2: Execute the Declared Runner

Run `run` with `--set surface=<declared surface>`. The loop writes the packet, re-reads it byte for byte, appends a `learning_event`, and only then issues an `executed_observation` receipt.

### Stage 3: Join and Report

Run `report` to join events and receipts into `unattested`, `binding_mismatch`, `receipt_failed` or `attested`, and read RuntimeAcceptance per event.

### Stage 4: Return to the Outcome and Qualify

Keep the proposal digest, pre-step delta, close-alert supersession and both exposure measures with the observation. Distinguish an operator choice from a timeout fallback. A plan, a deploy stamp or a capacity reading alone cannot establish an executed outcome. Use measured benefit, cost, risk budget, limit coverage and rollback duration to reassess the five axes.

When the real outcome is known, run `record-outcome` with any unforeseen impacts, then `qualify`. Report the verdict as returned; an ineligible verdict is the result.

## Artifacts and Verification Gates

- `learning-events.jsonl` and `receipts.jsonl` hash chains under the configured state directory, both verifying clean.
- Qualification verdict with its reasons and the propose-only authority.
- `tests/test_self_evolution_loop.py` covering refusals, attestation join, a passing and a failing runner, and injection resistance.

## Hard Boundaries

- Never assemble evidence for the purpose of passing qualification.
- Never mutate a skill, config or acceptance state from inside the loop; it records and proposes only.
- Never run a command that the operator-owned config layer does not declare.
