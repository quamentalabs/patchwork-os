---
name: pwos-decision-cmd
alias: decision-cmd
description: Domain-agnostic plan-only decision CMD that scores N-source consensus without silent reweighting, sizes a minimum-retain capacity pool, plans N paired reduce-then-allocate tranches, and ranks a five-strategy radar bundle into a hash-chained decision ledger.
category: decision-and-allocation-planning
tier: tier-2-methodology-shim
paradigms:
  - plan-only-authority
  - no-silent-reweight
  - paired-reduce-then-allocate
  - hash-chained-ledger
  - config-input-override
---

# Patchwork-OS Decision CMD (pwos-decision-cmd)

## Overview

This procedure turns neutral evidence about a set of assets (`ASSET_A` to `ASSET_J`) from several sources (`SOURCE_1` to `SOURCE_5`) into a reviewable, plan-only decision bundle. It is domain agnostic: an asset is any divisible holding, a source is any scored opinion feed, and `BUFFER_UNIT` is the reserve that funds or absorbs moves. The engine plans and records; it never executes, and every receipt states `orders_submitted: false`.

Entry points: `python -m patchwork_os.decision_cmd_engine --config-json config/decision_cmd.example.json [--input-json FILE] [--set key=value] <score|plan|record-delta|resolve-deadline|select|resolve|verify-ledger|pulse|render-html>` and `python -m patchwork_os.self_evolution_calibrator ... <validate|propose|rollback-check>`.

## Invariants

- Configuration resolves strictly as `config-json < input-json < --set`; `authority`, `source_weight_bounds`, `self_evolution_envelope`, the strategy catalog and the paired tranche contract are security-locked and refuse override.
- `authority` is `plan_only` on the config, every bundle, every ledger row and every receipt (`AUTHORITY_PLAN_ONLY_REQUIRED`).
- No silent reweight: a missing or stale source leaves an asset score `null`; remaining weights are never renormalized and no substitute value is invented. Weights must sit inside their bounds and sum exactly to the configured total.
- Capacity is computed once from opening inventory; the retain percentage and the minimum reducible amount can only ratchet tighter.
- Every paired tranche carries both legs, the reduce set never intersects the allocate set (per tranche and across the plan), the asset list equals the union of both legs, and cumulative allocation never exceeds cumulative reduce proceeds.
- The bundle holds exactly five options: one hold, two independent, two synergy options whose parents are at least two distinct non-synergy options. Scores, tiers and strengths are recomputed by the validator.
- Pulse phases advance `pre < active < post` and never regress; ratchet levels are non-decreasing and the reserve amount never loosens. Phase and session inputs match exactly (no trimming); a session id outside `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}` is refused with `SESSION_ID_INVALID`. With a ledger, every pulse of a session is checkpointed in `pulses.jsonl`, and a later pulse can neither lower the held phase nor the held reserve percentage or amount.
- Every non-hold option is verified on its final post-adjustment amounts: each leg total stays within `caps_after_rules` (`LEG_CAP_EXCEEDED`), group shares stay within the configured maximum (`GROUP_SHARE_EXCEEDED`), synergy allocation stays self-funded (`SELF_FUNDING_INSUFFICIENT`) and the gated barbell keeps its reserve share (`RESERVE_SHARE_INSUFFICIENT`). A violating option is blocked and never recommended; `validate_bundle` re-runs the same check from the bundle `limits`.
- A blocked option carries zero effective budget and zero amounts (`budgets_zeroed: true`); its would-be plan is kept only under `blocked_preview` with `authority: preview_only_not_selectable`, and `select` still refuses it.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Resolve Configuration and Validate Envelopes

Load the locked config, overlay the input document and apply at most the overrides the operator typed. Validate source weights against their bounds and the tunable fraction against its min, max and step grid. Refuse on any drift instead of correcting it.

### Stage 2: Score Consensus and Form the Allocate Basket

Verify each vote digest, refuse duplicate or reused evidence, exclude stale votes, apply per-source clamps and compute the weighted score only when every source is present. Engine 1 takes the top consensus scores; engine 2 takes filtered held positions through a pluggable rank function; the basket is their union without buffer assets.

### Stage 3: Evaluate the Pulse Ratchet and Capacity Pool

Derive the phase from the injected clock and cutoff, count guard triggers, classify the regime and lift the reserve floor monotonically. Compute minimum-retain capacity per position, apply the configured momentum-halving and group-share rules, and record every adjustment.

### Stage 4: Plan Paired Tranches and Rank Five Strategies

Choose `capacity.allocation_mode` as `equal_weight` or `capacity_weighted`. The latter requires enough combined capacity and a floor per slot. Distribute residual cents deterministically and conserve the entire percentage budget even across three or seven steps.

A confirmed positive close with zero alerts supersedes an earlier pre-window alert for the next cycle. Preserve the audit flag and any reserve already held in the same session. Compare both simple and funded exposure changes on the final amounts, excluding buffer slots. Only unguarded `NORMAL` uses the normal ceiling. Score five bounded axes from `decision_input.strategy_telemetry`, then apply the configured gates before ranking.

### Stage 5: Record, Select and Resolve Through the Ledger

Append the bundle to `proposals.jsonl`, record exactly one choice per bundle in `decisions.jsonl` after revision and digest checks, and resolve it only with a matching `If-Match` choice digest. Use four checkpoints for incremental review.

1. Persist the baseline with `plan` and `ledger.dir`.
2. Run `record-delta` and set these fields under `decision_input` using `bundle_id`, `observed_utc`, `window_utc`, signed `proposed_deltas` in percentage points and `hard_stop_reasons`. A hard stop always holds the plan. The default band is 15 percent (5 to 30) and the choice deadline is three minutes before the window (1 to 10).
3. Supply the returned row as `decision_input.delta_record` to `resolve-deadline`. The inclusive band allows a plan adjustment. Outside it, an on-time choice wins. At the deadline, rank selectable options by score, risk containment, long ROI, baseline preference and ascending identifier.
4. Repeat `plan` with `require_pre_step_delta=true` and the same window and row. The gate verifies the latest matching ledger entry and refuses stale, future, expired or unresolved observations. All outcomes remain plan-only.

Use `pwos wait-decision --store-root DIR --after-seq auto --kind choice` to wait for the next verified choice. Resume with the returned sequence. Exit 0 reports an event, 3 a timeout or empty `--once` check, and 2 invalid input or a corrupt chain. Zero timeout waits indefinitely unless `--once` is set.

### Stage 6: Close the Loop With Bounded Calibration

Feed measured counterfactual outcomes against the hold option into the calibrator. It proposes at most one step per epoch, only with enough measured records, marks weights without observations as bootstrapped, and emits a rollback condition. A non-hold record whose return series is `null` or empty is unmeasured and never counted (a hold record's return is 0 by definition). Weight moves only from a strictly worse source to a strictly better one on the performance metric (Brier, then hit rate); ties and a best source already at its upper bound produce no move, with the reason recorded in `weight_move_reason`. Apply a proposal only by editing the config layer.

## Artifacts and Verification Gates

- `plan.json` and `receipt.json` (config, input and effective digests, bundle digest, `orders_submitted: false`) written into a new directory via staged rename.
- `proposals.jsonl`, `decisions.jsonl`, `deltas.jsonl` and `pulses.jsonl` hash chains must all pass `verify-ledger`.
- Self-contained `decision_cmd.html` rendered from the plan with zero external assets. It builds a `select` input document only for a persisted proposal (`persistence.mode: persisted_proposal` with a proposal row digest bound to the bundle); an unpersisted preview is shown with `PREVIEW_NOT_PERSISTED` and its export stays disabled.
- Argument errors (`OUT_REQUIRED`, `OPTION_INVALID`, `OUT_DIR_EXISTS`, `SESSION_ID_INVALID`) are refused before any ledger or output directory is created.
- Determinism gate: three runs of `plan` on the same layers produce byte-identical output.
- Calibration proposal document with evidence counts, bootstrapped sources and the rollback rule.

## Hard Boundaries

- Never submit, route or execute an instruction; the authority is plan only and is security-locked.
- Never fill a missing source, renormalize weights at inference time or widen a locked bound.
- Never rebase capacity on a partially reduced position or loosen the reserve within a cycle.
- Never write real instrument identifiers, venue names, personal data or host paths into configs, tests or receipts; use neutral placeholders.
