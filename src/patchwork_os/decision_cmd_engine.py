# SPDX-License-Identifier: Apache-2.0
"""Domain-agnostic quantitative decision CMD: consensus, capacity, paired tranches, 5 strategies.

Pipeline (``plan`` subcommand; every artifact carries ``authority: "plan_only"`` and the
receipt always states ``orders_submitted: false`` - this module never executes anything)::

    N-source consensus  ->  dual-engine allocate basket  ->  pulse regime ratchet
        ->  minimum-retain capacity pool  ->  equal-weight reduce basket
        ->  N-tranche PAIRED_REDUCE_THEN_ALLOCATE plans  ->  5-strategy radar bundle
        ->  validator recompute  ->  receipt (+ optional hash-chained proposal row)

Contracts
---------
* **no_silent_reweight** - a missing or stale source leaves the asset score ``null``; the
  remaining weights are never renormalized and no substitute value is invented.  Weights and
  their bounds live in config (bounds are ``security_locked_keys``).
* **5 strategies** - ``S1_HOLD`` (exactly one hold), two independent options and two synergy
  options whose ``parents`` are >= 2 distinct non-synergy options.  Each option carries five
  facets on the radar axes from config; ``score = clamp(round_half_up(sum(v*w)/sum(w), 1))``,
  tier and strength thresholds from config; the validator recomputes them
  (``STRATEGY_COMPUTED_MISMATCH``).  Gating adjustments (blocked, hold-first, expansion
  penalty, full reserve) are applied *before* scoring so results are reproducible.
* **Pulse ratchet** - phases ``pre < active < post`` from an injected clock and cutoff; a
  phase can never regress (``PHASE_REGRESSION_REFUSED``); ratchet levels must be within
  ``[0, 100]`` and non-decreasing (``PULSE_RATCHET_INVALID``); the reserve amount is monotone.
* **Ledger** - ``proposals.jsonl`` and ``decisions.jsonl`` are SHA-256 hash chains via
  :class:`patchwork_os.hash_chain_ledger.HashChainLedger`; selections and resolutions are
  idempotent and guarded by revision, proposal digest and ``If-Match``.

CLI (``config-json < input-json < --set``)::

    python -m patchwork_os.decision_cmd_engine --config-json config/decision_cmd.example.json plan
    ... score | plan [--out-dir DIR] | select | resolve | verify-ledger | pulse | render-html --out FILE
"""
from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import os
import sys
import tempfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from . import tranche_binpack as tb
from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config
from .domain_cmd_store import DomainStoreError, validate_pre_action_receipt_gate
from .hash_chain_ledger import HashChainLedger, LedgerError, canonical_bytes
from .self_evolution_calibrator import (
    CalibrationError,
    jsonable,
    validate_fraction_envelope,
    validate_source_weights,
)

CONFIG_KIND = "pwos-decision-cmd-config"
PLAN_ONLY = "plan_only"
PHASE_ORDER = {"pre": 0, "active": 1, "post": 2}
RESOLUTION_STATUSES = ("consumed", "dismissed", "superseded")
ASSET_HTML = Path(__file__).resolve().parent / "assets" / "decision_cmd.html"
DATA_SLOT = '<script type="application/json" id="pwos-decision-data">{}</script>'


class DecisionError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _d(value: Any, field: str) -> Decimal:
    try:
        return tb.dec(value, field)
    except tb.TrancheError as exc:
        raise DecisionError("NUMBER_INVALID", field) from exc


def sha256_doc(obj: Any) -> str:
    return hashlib.sha256(canonical_bytes(jsonable(obj))).hexdigest()


def require_plan_only(doc: Mapping[str, Any], where: str) -> None:
    if doc.get("authority") != PLAN_ONLY:
        raise DecisionError("AUTHORITY_PLAN_ONLY_REQUIRED", where)


# ---------------------------------------------------------------------------
# 1. N-source consensus (no_silent_reweight)
# ---------------------------------------------------------------------------

def vote_evidence_sha256(vote: Mapping[str, Any]) -> str:
    """Digest of the canonical vote body ``{asset, source, as_of, value_pct}``."""
    body = {k: vote.get(k) for k in ("asset", "source", "as_of", "value_pct")}
    return hashlib.sha256(canonical_bytes(body)).hexdigest()


def score_consensus(votes: Sequence[Mapping[str, Any]], weights: Mapping[str, Decimal], *, as_of: str,
                    max_source_age_days: int, value_range_pct: Sequence[Any],
                    source_clamps_pct: Mapping[str, Sequence[Any]], universe: Iterable[str]) -> Dict[str, Any]:
    """Per-asset weighted consensus; a missing or stale source yields ``score: null``."""
    lo_v, hi_v = _d(value_range_pct[0], "value_range.lo"), _d(value_range_pct[1], "value_range.hi")
    today = date.fromisoformat(as_of)
    by_asset: Dict[str, Dict[str, Decimal]] = {a: {} for a in universe}
    exclusions: Dict[str, List[Dict[str, Any]]] = {a: [] for a in universe}
    evidence_owner: Dict[str, str] = {}
    for vote in votes:
        asset, source = str(vote.get("asset", "")), str(vote.get("source", ""))
        if source not in weights or asset not in by_asset:
            raise DecisionError("UNMAPPED_VOTE", f"{asset}/{source}")
        if source in by_asset[asset] or any(e["source"] == source for e in exclusions[asset]):
            raise DecisionError("DUPLICATE_VOTE", f"{asset}/{source}")
        sha = str(vote.get("evidence_sha256", ""))
        if sha != vote_evidence_sha256(vote):
            raise DecisionError("EVIDENCE_HASH_MISMATCH", f"{asset}/{source}")
        owner = evidence_owner.setdefault(sha, source)
        if owner != source:
            raise DecisionError("REUSED_EVIDENCE", f"{asset}/{source}")
        value = _d(vote.get("value_pct"), f"{asset}/{source}.value_pct")
        if not (lo_v <= value <= hi_v):
            raise DecisionError("VALUE_OUT_OF_RANGE", f"{asset}/{source}={value}")
        age = (today - date.fromisoformat(str(vote.get("as_of")))).days
        if not (0 <= age <= int(max_source_age_days)):
            exclusions[asset].append({"source": source, "reason": "STALE_SOURCE", "age_days": age})
            continue
        if source in source_clamps_pct:
            c_lo, c_hi = (_d(x, f"clamp.{source}") for x in source_clamps_pct[source])
            value = min(max(value, c_lo), c_hi)
        by_asset[asset][source] = value
    table: Dict[str, Dict[str, Any]] = {}
    for asset in sorted(by_asset):
        got = by_asset[asset]
        missing = sorted(set(weights) - set(got) - {e["source"] for e in exclusions[asset]})
        complete = not missing and not exclusions[asset]
        score = (sum((got[s] * weights[s] for s in got), Decimal(0)) / 100) if complete else None
        table[asset] = {"score": score, "missing": missing, "exclusions": exclusions[asset],
                        "voted": sorted(got), "order_eligible": False,
                        "confidence": "complete" if complete else "incomplete_no_reweight"}
    return table


def default_internal_rank(position: Mapping[str, Any]) -> tuple:
    """Pluggable engine-2 ranking: deepest unrealized loss first, then asset name."""
    return (_d(position.get("unrealized_pct", 0), "unrealized_pct"), str(position.get("asset")))


def dual_engine_basket(consensus: Mapping[str, Mapping[str, Any]], positions: Sequence[Mapping[str, Any]], *,
                       engine1_top_k: int, engine2: Mapping[str, Any], buffer_assets: Iterable[str],
                       rank_fn: Callable[[Mapping[str, Any]], Any] = default_internal_rank) -> Dict[str, Any]:
    """Engine 1 = top consensus scores; engine 2 = filtered held positions; basket = union - buffers."""
    buffers = set(buffer_assets)
    scored = [(v["score"], a) for a, v in consensus.items() if v["score"] is not None]
    engine1 = [a for _, a in sorted(scored, key=lambda t: (-t[0], t[1]))][: int(engine1_top_k)]
    unscored = sorted(a for a, v in consensus.items() if v["score"] is None)
    max_unreal = _d(engine2["max_unrealized_pct"], "engine2.max_unrealized_pct")
    max_mark = _d(engine2["max_mark_value"], "engine2.max_mark_value")
    min_abs = _d(engine2["min_abs_unrealized_value"], "engine2.min_abs_unrealized_value")
    eligible = [p for p in positions
                if p.get("engine2_eligible", True)
                and p.get("unrealized_pct") is not None and _d(p["unrealized_pct"], "unrealized_pct") <= max_unreal
                and _d(p.get("mark_value", 0), "mark_value") < max_mark
                and abs(_d(p.get("unrealized_value", 0), "unrealized_value")) >= min_abs]
    engine2_pick = [str(p["asset"]) for p in sorted(eligible, key=rank_fn)][: int(engine2["top_k"])]
    basket: List[str] = []
    for asset in engine1 + engine2_pick:
        if asset not in basket and asset not in buffers:
            basket.append(asset)
    return {"engine1": engine1, "engine2": engine2_pick, "allocate_basket": basket, "unscored": unscored}


# ---------------------------------------------------------------------------
# 2. Pulse regime ratchet
# ---------------------------------------------------------------------------

def _ts(text: Any, field: str) -> datetime:
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        raise DecisionError("TIMESTAMP_INVALID", field) from None
    if moment.tzinfo is None:
        raise DecisionError("TIMESTAMP_NAIVE", field)
    return moment


def validate_ratchet_levels(levels: Sequence[Any]) -> List[Decimal]:
    out = [_d(x, "ratchet_level") for x in levels]
    if not out or any(not (Decimal(0) <= x <= Decimal(100)) for x in out) or any(b < a for a, b in zip(out, out[1:])):
        raise DecisionError("PULSE_RATCHET_INVALID", str(levels))
    return out


def determine_phase(session_phase: str, now: datetime, cutoff: datetime) -> str:
    if session_phase == "closed":
        return "skipped"
    if session_phase == "pre":
        return "pre"
    if now > cutoff:
        return "post"
    if session_phase == "active":
        return "active"
    raise DecisionError("PHASE_INPUT_INVALID", session_phase)


def classify_regime(inputs: Optional[Mapping[str, Any]], rules: Mapping[str, Any]) -> str:
    if not inputs or inputs.get("reference_age_days") is None:
        return "UNKNOWN"
    if _d(inputs["reference_age_days"], "reference_age_days") > _d(rules["max_reference_age_days"], "max_reference_age_days"):
        return "UNKNOWN"
    vol = inputs.get("volatility_change_pct")
    bench = inputs.get("benchmark_change_pct")
    if vol is None or bench is None:
        return "UNKNOWN"
    if (_d(vol, "volatility_change_pct") >= _d(rules["stress_volatility_change_at_least"], "stress_vol")
            or _d(bench, "benchmark_change_pct") <= _d(rules["stress_benchmark_change_at_most"], "stress_bench")):
        return "STRESS"
    return "NORMAL"


def monotone_reserve(floor_pct: Decimal, ledger: Mapping[str, Any]) -> Dict[str, Any]:
    """``reserved = max(previous, ceil_cent(reductions*floor/100))``; never loosens."""
    reductions = _d(ledger.get("confirmed_net_reductions", 0), "confirmed_net_reductions")
    previous = _d(ledger.get("previous_reserved", 0), "previous_reserved")
    reserved = max(previous, tb.ceil_cent(reductions * floor_pct / 100))
    raw = reductions - reserved - sum((_d(ledger.get(k, 0), k) for k in ("spent", "pending", "fees")), Decimal(0))
    return {"reserved": reserved, "available": max(Decimal(0), raw), "breach": raw < 0}


def evaluate_pulse(pulse: Mapping[str, Any], rules: Mapping[str, Any]) -> Dict[str, Any]:
    levels = validate_ratchet_levels(rules["ratchet_levels_pct"])
    phase = determine_phase(str(pulse.get("session_phase", "")), _ts(pulse.get("now"), "now"),
                            _ts(pulse.get("execution_cutoff"), "execution_cutoff"))
    prior = pulse.get("prior_phase")
    if prior is not None and phase in PHASE_ORDER and PHASE_ORDER[phase] < PHASE_ORDER.get(str(prior), -1):
        raise DecisionError("PHASE_REGRESSION_REFUSED", f"{prior} -> {phase}")
    if phase == "skipped":
        return {"phase": phase, "checkpoint_mode": "skipped_closed_session", "reserve_pct": levels[-1]}
    thresholds = {a: _d(t, f"threshold.{a}") for a, t in rules["guard_thresholds_pct"].items()}
    gaps = pulse.get("guard_gaps_pct") or {}
    multiple = _d(rules.get("critical_multiple", 2), "critical_multiple")
    missing = sorted(a for a in thresholds if gaps.get(a) is None)
    triggered: List[str] = []
    alerts: List[Dict[str, Any]] = []
    for asset in sorted(thresholds):
        if gaps.get(asset) is None:
            continue
        gap, limit = _d(gaps[asset], f"gap.{asset}"), thresholds[asset]
        if gap <= -limit:
            triggered.append(asset)
        if abs(gap) >= limit:
            alerts.append({"asset": asset, "gap_pct": gap,
                           "severity": "critical" if abs(gap) >= multiple * limit else "high"})
    if pulse.get("event_flags"):
        alerts.append({"asset": None, "gap_pct": None, "severity": "high", "event": "EVENT_FLAG"})
    guard_pct = levels[min(len(triggered), len(levels) - 1)]
    regime = classify_regime(pulse.get("regime_inputs"), rules["regime"])
    if alerts:
        alert_level = "ALERT"
    elif missing:
        alert_level = "DEGRADED_MISSING_DATA"
    elif pulse.get("feed_failed"):
        alert_level = "DEGRADED"
    else:
        alert_level = "CLEAR"
    if missing:
        stance = "DEGRADED_MISSING_DATA"
    elif any(a["gap_pct"] is not None and a["gap_pct"] < 0 for a in alerts):
        stance = "RISK_OFF_GAP_DOWN"
    elif any(a["gap_pct"] is not None and a["gap_pct"] > 0 for a in alerts):
        stance = "RISK_ON_GAP_UP"
    elif pulse.get("event_flags"):
        stance = "VOLATILE_EVENT"
    elif pulse.get("feed_failed"):
        stance = "DEGRADED_FEED"
    else:
        stance = f"CALM_{phase.upper()}"
    floors = [guard_pct] + [_d(x, "supplied_floor_pct") for x in pulse.get("supplied_floor_pct", [])]
    if regime == "STRESS":
        floors.append(_d(rules["regime"]["stress_floor_pct"], "stress_floor_pct"))
    if regime == "UNKNOWN":
        floors.append(_d(rules["regime"]["unknown_floor_pct"], "unknown_floor_pct"))
    floor_pct = min(max(floors), Decimal(100))
    return {
        "phase": phase,
        "checkpoint_mode": {"pre": "pre_plan_only", "active": "active_plan_only", "post": "observe_only_post_cutoff"}[phase],
        "triggered_guards": triggered, "alerts": alerts, "alert_count": len(alerts),
        "missing_guards": missing, "alert_level": alert_level, "regime": regime, "regime_stance": stance,
        "guard_reserve_pct": guard_pct, "reserve_pct": floor_pct,
        "reserve": monotone_reserve(floor_pct, pulse.get("reserve_ledger") or {}),
    }


# ---------------------------------------------------------------------------
# 3. Five-strategy radar selector
# ---------------------------------------------------------------------------

def score_facets(values: Sequence[Decimal], weights: Sequence[Decimal], cfg: Mapping[str, Any]) -> Dict[str, Any]:
    total_w = sum(weights, Decimal(0))
    raw = sum((v * w for v, w in zip(values, weights)), Decimal(0)) / total_w
    score = min(max(tb.round_half_up(raw, 1), Decimal(0)), Decimal(100))
    tier = next((name for name, floor in cfg["tiers"] if score >= _d(floor, "tier")), cfg["tier_floor"])
    strength = next((int(level) for level, floor in cfg["strength"] if score >= _d(floor, "strength")), int(cfg["strength_floor"]))
    return {"score": score, "tier": tier, "strength": strength}


def _facets_for(option_id: str, cfg: Mapping[str, Any], overrides: Mapping[str, Any]) -> List[Dict[str, Any]]:
    axes = cfg["radar_axes"]
    src = overrides.get(option_id) or cfg["strategy_default_facets"][option_id]
    values = src["values"]
    if len(values) != len(axes):
        raise DecisionError("FACET_COUNT_INVALID", option_id)
    basis = str(src.get("basis", ""))
    if basis not in cfg["allowed_facet_bases"]:
        raise DecisionError("FACET_BASIS_INVALID", f"{option_id}:{basis}")
    reason = str(src.get("reason", "")).strip()
    if not reason:
        raise DecisionError("FACET_REASON_REQUIRED", option_id)
    out = []
    for axis, value in zip(axes, values):
        v = _d(value, f"{option_id}.{axis['id']}")
        if not (Decimal(0) <= v <= Decimal(100)):
            raise DecisionError("FACET_VALUE_INVALID", f"{option_id}.{axis['id']}")
        out.append({"facet": axis["id"], "value": v, "weight": _d(axis["weight"], axis["id"]), "basis": basis, "reason": reason})
    return out


def _adjust(facets: List[Dict[str, Any]], caps: Mapping[str, Any], mode: str, rule: str) -> List[str]:
    notes = []
    for f in facets:
        if f["facet"] in caps:
            bound = _d(caps[f["facet"]], f"{rule}.{f['facet']}")
            new = max(f["value"], bound) if mode == "max" else min(f["value"], bound)
            if new != f["value"]:
                f["value"] = new
                notes.append(f"{rule}:{f['facet']}")
    return notes


def risk_expansion_blocked(regime: str, reserve_pct: Decimal, reduce_assets: Sequence[str], allocate_assets: Sequence[str],
                           sensitivity: Mapping[str, Any], rules: Mapping[str, Any]) -> Optional[str]:
    """Return a reason string when allocating would expand risk under the configured guard."""
    if regime == "UNKNOWN":
        return "REGIME_UNKNOWN"
    active = regime in rules["active_regimes"] or reserve_pct >= _d(rules["active_reserve_pct_at_least"], "active_reserve")
    sens_r = [_d(sensitivity[a], a) for a in reduce_assets if sensitivity.get(a) is not None]
    sens_a = [_d(sensitivity[a], a) for a in allocate_assets if sensitivity.get(a) is not None]
    complete = len(sens_r) == len(reduce_assets) and len(sens_a) == len(allocate_assets)
    if active and not complete:
        return "SENSITIVITY_COVERAGE_INCOMPLETE"
    if sens_r and sens_a and (tb.mean(sens_a) - tb.mean(sens_r)) > _d(rules["max_mean_sensitivity_gap"], "gap"):
        return "MEAN_SENSITIVITY_GAP"
    if active and any(s < _d(rules["low_sensitivity_below"], "low") for s in sens_r) and any(
            s > _d(rules["high_sensitivity_above"], "high") for s in sens_a):
        return "LOW_TO_HIGH_SENSITIVITY_SWAP"
    return None


def validate_bundle(bundle: Mapping[str, Any], cfg: Mapping[str, Any]) -> Dict[str, Any]:
    """Validator recompute: composition, hold rules, synergy parents, computed scores, paired plans."""
    require_plan_only(bundle, "bundle")
    options = list(bundle.get("options") or [])
    ids = [o.get("option_id") for o in options]
    if len(options) != 5 or len(set(ids)) != 5:
        raise DecisionError("STRATEGY_COUNT_INVALID", str(len(options)))
    holds = [o for o in options if o.get("kind") == "hold"]
    synergy = [o for o in options if o.get("kind") == "synergy"]
    if len(holds) != 1 or len(synergy) != 2 or len(options) - len(synergy) != 3:
        raise DecisionError("STRATEGY_COMPOSITION_INVALID")
    hold = holds[0]
    if (hold["option_id"] not in cfg["hold_option_ids"] or _d(hold.get("turnover_pct", 0), "turnover") != 0
            or hold.get("targets", {}).get("reduce") or hold.get("targets", {}).get("allocate")
            or any(t.get("action") != tb.HOLD_ACTION or t.get("assets") or _d(t.get("budget_pct", 0), "budget") != 0
                   for t in hold.get("tranches", []))):
        raise DecisionError("STRATEGY_HOLD_INVALID", hold["option_id"])
    non_synergy = {o["option_id"] for o in options if o.get("kind") != "synergy"}
    axes = cfg["radar_axes"]
    tol_w = _d(cfg["weight_tolerance"], "weight_tolerance")
    tol_s = _d(cfg["score_tolerance"], "score_tolerance")
    for opt in options:
        if opt.get("kind") == "synergy":
            parents = list(opt.get("parents") or [])
            if len(set(parents)) < 2 or not set(parents) <= non_synergy:
                raise DecisionError("STRATEGY_SYNERGY_PARENTS_INVALID", opt["option_id"])
            if not str(opt.get("synergy_basis", "")).strip() or not str(opt.get("counterpart_limit_coverage", "")).strip():
                raise DecisionError("STRATEGY_SYNERGY_BASIS_REQUIRED", opt["option_id"])
        computed = opt.get("computed")
        if not computed:
            raise DecisionError("STRATEGY_COMPUTED_REQUIRED", opt["option_id"])
        facets = opt.get("facets") or []
        if [f.get("facet") for f in facets] != [a["id"] for a in axes]:
            raise DecisionError("STRATEGY_COMPUTED_MISMATCH", f"{opt['option_id']}: facet order")
        for f, axis in zip(facets, axes):
            if abs(_d(f["weight"], "weight") - _d(axis["weight"], "axis")) > tol_w:
                raise DecisionError("STRATEGY_COMPUTED_MISMATCH", f"{opt['option_id']}: weight {f['facet']}")
        again = score_facets([_d(f["value"], "value") for f in facets], [_d(f["weight"], "weight") for f in facets], cfg)
        if (abs(_d(computed["score"], "score") - again["score"]) > tol_s or computed["tier"] != again["tier"]
                or int(computed["strength"]) != again["strength"]):
            raise DecisionError("STRATEGY_COMPUTED_MISMATCH", opt["option_id"])
        if opt["option_id"] in cfg["paired_required_option_ids"] and opt.get("selectable"):
            try:
                tb.validate_paired_plan(opt["plan"], action=cfg["paired_tranche_action"],
                                        execution_order=cfg["paired_execution_order"])
            except tb.TrancheError as exc:
                raise DecisionError("STRATEGY_" + exc.code, opt["option_id"]) from exc
    return {"ok": True, "options": len(options)}


def rank_conflict_check(scores: Mapping[str, Decimal], flags: Mapping[str, bool], selectable: Mapping[str, bool],
                        ids: Mapping[str, str]) -> None:
    s1, s2, s4, s5 = (scores[ids[k]] for k in ("hold", "reduce", "rotation", "barbell"))
    others = [v for k, v in scores.items() if k != ids["hold"]]
    if flags["hold_first"] and s1 <= max(others):
        raise DecisionError("RANK_CONFLICT", "hold-first active but hold is not top")
    if flags["expansion_penalty"] and selectable[ids["rotation"]]:
        comparators = [s1] + [scores[ids[k]] for k in ("reduce", "barbell") if selectable[ids[k]]]
        if s4 >= min(comparators):
            raise DecisionError("RANK_CONFLICT", "expansion penalty active but rotation still ranks")
    if flags["full_reserve"] and max(s1, s2) <= s5:
        raise DecisionError("RANK_CONFLICT", "full reserve but barbell outranks hold and reduce")


def _equal_legs(total: Decimal, assets: Sequence[str]) -> Dict[str, Decimal]:
    if not assets:
        return {}
    parts = tb.split_cents(tb.ceil_cent(total), len(assets))
    return dict(zip(assets, parts))


def build_plan(cfg: Mapping[str, Any], rank_fn: Callable[[Mapping[str, Any]], Any] = default_internal_rank) -> Dict[str, Any]:
    """Run the full plan-only pipeline on the resolved config; returns the bundle and context."""
    require_plan_only(cfg, "config")
    for key in ("paired_tranche_action", "paired_execution_order"):
        if cfg[key] != {"paired_tranche_action": tb.PAIRED_ACTION, "paired_execution_order": tb.PAIRED_EXECUTION_ORDER}[key]:
            raise DecisionError("PAIRED_CONTRACT_INVALID", key)
    inp = cfg.get("decision_input")
    if not isinstance(inp, Mapping):
        raise DecisionError("DECISION_INPUT_REQUIRED")
    if "authority" in inp and inp["authority"] != PLAN_ONLY:
        raise DecisionError("AUTHORITY_PLAN_ONLY_REQUIRED", "decision_input")
    cons_cfg = cfg["consensus"]
    try:
        weights = validate_source_weights(cons_cfg["weights_pct"], cfg["source_weight_bounds"],
                                          sum_must_equal=cons_cfg["sum_must_equal"],
                                          no_inference_time_reweighting=cons_cfg.get("no_inference_time_reweighting"))
        fraction = validate_fraction_envelope(cfg["self_evolution_variables"]["max_reduce_fraction"],
                                              cfg["self_evolution_envelope"]["max_reduce_fraction"])
    except CalibrationError as exc:
        raise DecisionError(exc.code, exc.detail) from exc
    positions = list(inp.get("positions") or [])
    held = [str(p["asset"]) for p in positions]
    universe = sorted(set(inp.get("universe") or []) | set(held))
    consensus = score_consensus(inp.get("votes") or [], weights, as_of=str(inp["as_of"]),
                                max_source_age_days=int(cons_cfg["max_source_age_days"]),
                                value_range_pct=cons_cfg["value_range_pct"],
                                source_clamps_pct=cons_cfg.get("source_clamps_pct") or {}, universe=universe)
    buffers = list(cfg["buffer_assets"])
    engines = dual_engine_basket(consensus, positions, engine1_top_k=int(cons_cfg["engine1_top_k"]),
                                 engine2=cfg["engine2"], buffer_assets=buffers, rank_fn=rank_fn)
    pulse = evaluate_pulse(inp["pulse"], cfg["pulse"])
    reserve_pct = pulse["reserve_pct"]
    regime = pulse.get("regime", "UNKNOWN")
    cap_cfg = cfg["capacity"]
    cap_table = tb.capacity_table(positions, max_reduce_fraction=fraction, residual_unit=cap_cfg["residual_unit"],
                                  min_reducible=cap_cfg["min_reducible"], prior_retain_pct=inp.get("prior_retain_pct"),
                                  prior_min_reducible=inp.get("prior_min_reducible"),
                                  open_activity_assets=inp.get("open_activity_assets") or [])
    caps = {a: r["cap"] for a, r in cap_table["limits"].items()}
    momentum_notes: List[Dict[str, Any]] = []
    if cap_cfg["momentum"]["enabled"]:
        caps, momentum_notes = tb.apply_momentum_halving(
            caps, {str(p["asset"]): p for p in positions},
            session_change_pct_above=cap_cfg["momentum"]["session_change_pct_above"],
            require_unrealized_gain=bool(cap_cfg["momentum"]["require_unrealized_gain"]),
            factor=cap_cfg["momentum"]["factor"])
    tr_cfg = cfg["tranches"]
    sched = tr_cfg.get("schedule")
    count = int(tr_cfg["count"])
    times = None
    if sched:
        times = tb.schedule_slots(tb.hhmm_to_minute(sched["start"]), tb.hhmm_to_minute(sched["close"]), count,
                                  interval_min=int(sched["interval_min"]), cutoff_buffer_min=int(sched["cutoff_buffer_min"]),
                                  lead_min=int(sched["lead_min"]))
        if not times:
            raise DecisionError("NO_TRANCHE_SLOTS")
        count = len(times)
    tick = _d(tr_cfg["tick"], "tick")
    allocate = engines["allocate_basket"]
    scores = {a: v["score"] for a, v in consensus.items()}
    ranking = tb.rank_reduce_candidates(positions, caps, allocate_assets=allocate, buffer_assets=buffers,
                                        scores=scores, preference=inp.get("reduce_preference") or [],
                                        min_reducible=cap_table["min_reducible"], tranche_minimum=tick * count,
                                        protect_score_above=cap_cfg.get("protect_score_above"))
    risk_assets = allocate if reserve_pct < 100 else []
    gross_rotation = tb.required_gross(allocate, 0, None, count, tick) if allocate else Decimal(0)
    if risk_assets or reserve_pct >= 100:
        gross_barbell = tb.required_gross(risk_assets, reserve_pct, buffers[0] if buffers else None, count, tick)
    else:
        gross_barbell = Decimal(0)
    targets = [g for g in (gross_rotation, gross_barbell) if g > 0]
    basket = tb.search_equal_weight_basket(ranking["ranked"], caps, targets, basket_limit=int(tr_cfg["basket_limit"]))
    reduce_assets = basket["selected"]
    groups = {str(p["asset"]): str(p["group"]) for p in positions if p.get("group")}

    def capped_reduce(total: Decimal) -> tuple[Dict[str, Decimal], List[Dict[str, Any]]]:
        legs = _equal_legs(total, reduce_assets)
        if not legs:
            return legs, []
        return tb.apply_group_share_cap(legs, groups, max_group_share_pct=cap_cfg["max_group_share_pct"]) if groups else (legs, [])

    total_mark = sum((_d(p.get("mark_value", 0), "mark_value") for p in positions), Decimal(0)) or Decimal(1)
    min_leg = tr_cfg["min_leg"]
    ids = cfg["strategy_ids"]
    blocked: Dict[str, str] = {}
    plans: Dict[str, Dict[str, Any]] = {}

    def turnover(amount: Decimal) -> Decimal:
        return tb.round_half_up(amount * 100 / total_mark, 2)

    # S2 independent reduce
    r_legs, group_notes = capped_reduce(gross_rotation if gross_rotation > 0 else tick * count)
    if not reduce_assets:
        blocked[ids["reduce"]] = "NO_REDUCE_CANDIDATES"
    plans[ids["reduce"]] = {"targets": {"reduce": sorted(r_legs), "allocate": []},
                            "tranches": tb.single_sided_tranches(r_legs, tranche_count=count, min_leg=min_leg,
                                                                 action=tb.REDUCE_ONLY_ACTION, times=times) if r_legs else [],
                            "turnover_pct": turnover(sum(r_legs.values(), Decimal(0)))}
    # S3 independent allocate from buffer funds
    a_legs = {a: tick * count for a in allocate}
    a_total = sum(a_legs.values(), Decimal(0))
    if not allocate:
        blocked[ids["allocate"]] = "NO_ALLOCATE_CANDIDATES"
    elif a_total > _d(inp.get("available_buffer", 0), "available_buffer"):
        blocked[ids["allocate"]] = "STRATEGY_FUNDING_INSUFFICIENT"
    plans[ids["allocate"]] = {"targets": {"reduce": [], "allocate": sorted(a_legs)},
                              "tranches": tb.single_sided_tranches(a_legs, tranche_count=count, min_leg=min_leg,
                                                                   action=tb.ALLOCATE_ONLY_ACTION, times=times) if a_legs else [],
                              "turnover_pct": turnover(a_total)}
    # S4 self-funded rotation and S5 gated barbell (paired)
    for key, gross, alloc_legs in (
        ("rotation", gross_rotation, dict(a_legs)),
        ("barbell", gross_barbell, {a: tick * count for a in risk_assets}),
    ):
        oid = ids[key]
        legs, _ = capped_reduce(gross)
        if key == "barbell" and buffers:
            retained = sum(legs.values(), Decimal(0)) - sum(alloc_legs.values(), Decimal(0))
            if retained > 0:
                alloc_legs[buffers[0]] = retained
        cov = tb.coverage(caps, reduce_assets, gross)
        reason = None
        if not reduce_assets or not alloc_legs:
            reason = "PAIRED_TRANCHE_INCOMPLETE"
        elif not cov["sufficient"] or sum(legs.values(), Decimal(0)) < sum(alloc_legs.values(), Decimal(0)):
            reason = "STRATEGY_FUNDING_INSUFFICIENT"
        plan: Dict[str, Any] = {}
        if reason is None:
            try:
                plan = tb.plan_paired_tranches(legs, alloc_legs, tranche_count=count, min_leg=min_leg, times=times,
                                               action=cfg["paired_tranche_action"], execution_order=cfg["paired_execution_order"])
            except tb.TrancheError as exc:
                reason = exc.code
        if reason:
            blocked[oid] = reason
        plans[oid] = {"targets": {"reduce": sorted(legs), "allocate": sorted(alloc_legs)}, "plan": plan,
                      "tranches": plan.get("tranches", []), "coverage": cov,
                      "turnover_pct": turnover(sum(legs.values(), Decimal(0)))}
    guard = risk_expansion_blocked(regime, reserve_pct, reduce_assets, allocate, inp.get("sensitivity") or {},
                                   cfg["risk_expansion_guard"])
    if guard:
        for oid in cfg["risk_expansion_guard"]["applies_to"]:
            blocked.setdefault(oid, "RISK_EXPANSION_BLOCKED:" + guard)
    if pulse["phase"] in ("post", "skipped"):
        for oid in ids.values():
            if oid != ids["hold"]:
                blocked.setdefault(oid, "PHASE_OBSERVE_ONLY")
    gating = cfg["gating"]
    flags = {
        "hold_first": regime == "UNKNOWN" or not reduce_assets,
        "expansion_penalty": regime in gating["expansion_penalty_regimes"]
        or reserve_pct >= _d(gating["expansion_penalty_reserve_pct_at_least"], "expansion_reserve"),
        "full_reserve": reserve_pct >= 100,
    }
    overrides = inp.get("strategy_facets") or {}
    options: List[Dict[str, Any]] = []
    for entry in cfg["strategy_catalog"]:
        oid = entry["option_id"]
        facets = _facets_for(oid, cfg, overrides)
        notes: List[str] = []
        if oid in blocked:
            for f in facets:
                f["value"] = Decimal(0)
            notes.append("BLOCKED")
        else:
            if flags["hold_first"] and oid == ids["hold"]:
                notes += _adjust(facets, gating["hold_first_floor"], "max", "HOLD_FIRST")
            if flags["expansion_penalty"] and oid in gating["expansion_penalty_targets"]:
                notes += _adjust(facets, gating["expansion_penalty_cap"], "min", "EXPANSION_PENALTY")
            if flags["full_reserve"] and oid in gating["full_reserve_targets"]:
                notes += _adjust(facets, gating["full_reserve_cap"], "min", "FULL_RESERVE")
        computed = score_facets([f["value"] for f in facets], [f["weight"] for f in facets], cfg)
        option = {"option_id": oid, "kind": entry["kind"], "label": entry["label"], "parents": list(entry.get("parents", [])),
                  "facets": facets, "computed": computed, "selectable": oid not in blocked,
                  "blocked_reason": blocked.get(oid), "adjustments": notes}
        for k in ("synergy_basis", "counterpart_limit_coverage"):
            if k in entry:
                option[k] = entry[k]
        if oid == ids["hold"]:
            option.update({"turnover_pct": Decimal(0), "targets": {"reduce": [], "allocate": []},
                           "tranches": tb.hold_tranches(count, times)})
        else:
            option.update(plans[oid])
            if oid in blocked:
                option["budgets_zeroed"] = True
        options.append(option)
    score_map = {o["option_id"]: o["computed"]["score"] for o in options}
    rank_conflict_check(score_map, flags, {o["option_id"]: o["selectable"] for o in options}, ids)
    best = max((o for o in options if o["selectable"]), key=lambda o: o["computed"]["score"])  # stable: first max wins
    bundle_body = {
        "authority": PLAN_ONLY, "revision": int(inp.get("revision", 1)), "as_of": inp["as_of"],
        "options": options, "recommended_option_id": best["option_id"], "comparison_option_id": ids["hold"],
        "flags": flags, "reserve_pct": reserve_pct, "regime": regime, "phase": pulse["phase"],
        "self_evolution_state": {"epoch": cfg["self_evolution_variables"]["epoch"], "max_reduce_fraction": fraction,
                                 "envelope": cfg["self_evolution_envelope"]["max_reduce_fraction"]},
    }
    proposal_sha = sha256_doc(bundle_body)
    bundle = {**bundle_body, "bundle_id": "bundle-" + proposal_sha[:16], "proposal_sha256": proposal_sha}
    validate_bundle(bundle, cfg)
    return {
        "authority": PLAN_ONLY, "consensus": consensus, "engines": engines, "pulse": pulse,
        "capacity": {**cap_table, "caps_after_rules": caps, "momentum": momentum_notes, "group_share": group_notes},
        "reduce_ranking": ranking, "reduce_basket": basket,
        "pool": {"gross_rotation": gross_rotation, "gross_barbell": gross_barbell, "tranche_count": count, "times": times},
        "bundle": bundle,
    }


# ---------------------------------------------------------------------------
# 4. Ledgers: proposals.jsonl + decisions.jsonl
# ---------------------------------------------------------------------------

def _strip_chain(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if k not in ("utc", "prev_sha256", "sha256")}


class DecisionLedger:
    """Proposal and decision hash chains in one directory; every row is ``authority: plan_only``."""

    def __init__(self, directory: Path | str) -> None:
        self.dir = Path(directory)
        self.proposals = HashChainLedger(self.dir / "proposals.jsonl")
        self.decisions = HashChainLedger(self.dir / "decisions.jsonl")

    def _rows(self, ledger: HashChainLedger) -> List[Dict[str, Any]]:
        rows = ledger.rows()
        for row in rows:
            if row.get("kind") != "ledger_repair":
                require_plan_only(row, f"row {row.get('sha256', '')[:12]}")
        return rows

    def propose(self, bundle: Mapping[str, Any]) -> Dict[str, Any]:
        require_plan_only(bundle, "bundle")
        record = {"kind": "strategy_proposal", "authority": PLAN_ONLY, "bundle_id": bundle["bundle_id"],
                  "revision": int(bundle["revision"]), "proposal_sha256": bundle["proposal_sha256"],
                  "as_of": bundle["as_of"], "recommended_option_id": bundle["recommended_option_id"],
                  "options": [{"option_id": o["option_id"], "selectable": bool(o["selectable"]),
                               "blocked_reason": o.get("blocked_reason")} for o in bundle["options"]]}

        def existing(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            return next((r for r in rows if _strip_chain(r) == record), None)

        self._rows(self.proposals)
        return self.proposals.append(record, existing=existing)

    def _latest_proposal(self, bundle_id: str) -> Dict[str, Any]:
        rows = [r for r in self._rows(self.proposals) if r.get("bundle_id") == bundle_id]
        if not rows:
            raise DecisionError("BUNDLE_UNKNOWN", bundle_id)
        return rows[-1]

    def select(self, selection: Mapping[str, Any], *, max_note_chars: int) -> Dict[str, Any]:
        proposal = self._latest_proposal(str(selection.get("bundle_id", "")))
        if int(selection.get("revision", -1)) != int(proposal["revision"]):
            raise DecisionError("REVISION_STALE")
        if selection.get("proposal_sha256") != proposal["proposal_sha256"]:
            raise DecisionError("PROPOSAL_CHANGED")
        options = {o["option_id"]: o for o in proposal["options"]}
        option = options.get(str(selection.get("option_id", "")))
        if option is None:
            raise DecisionError("OPTION_UNKNOWN", str(selection.get("option_id")))
        note = selection.get("custom_note")
        if note is not None and len(str(note)) > int(max_note_chars):
            raise DecisionError("CUSTOM_NOTE_TOO_LONG")
        if not option["selectable"]:
            reason = str(option.get("blocked_reason") or "")
            code = "RISK_EXPANSION_BLOCKED" if reason.startswith("RISK_EXPANSION") else (
                "STRATEGY_FUNDING_INSUFFICIENT" if "FUNDING" in reason else "OPTION_NOT_SELECTABLE")
            raise DecisionError(code, reason)
        record = {"kind": "strategy_choice", "authority": PLAN_ONLY, "bundle_id": proposal["bundle_id"],
                  "revision": int(proposal["revision"]), "proposal_sha256": proposal["proposal_sha256"],
                  "option_id": option["option_id"], "actor": str(selection.get("actor", "operator"))}
        if note is not None:
            record["custom_note"] = str(note)

        def existing(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            mine = [r for r in rows if r.get("bundle_id") == record["bundle_id"]]
            if any(r.get("kind") == "strategy_resolved" for r in mine):
                raise DecisionError("ALREADY_RESOLVED")
            for r in mine:
                if r.get("kind") == "strategy_choice":
                    body = {k: v for k, v in _strip_chain(r).items() if k != "seq"}
                    if body == record:
                        return r
                    raise DecisionError("ALREADY_SELECTED", r["option_id"])
            return None

        self._rows(self.decisions)
        return self.decisions.append(lambda rows: {**record, "seq": len(rows) + 1}, existing=existing)

    def resolve(self, resolution: Mapping[str, Any]) -> Dict[str, Any]:
        bundle_id = str(resolution.get("bundle_id", ""))
        status = str(resolution.get("status", ""))
        if status not in RESOLUTION_STATUSES:
            raise DecisionError("RESOLUTION_STATUS_INVALID", status)
        if_match = resolution.get("if_match")

        def existing(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            mine = [r for r in rows if r.get("bundle_id") == bundle_id]
            choice = next((r for r in mine if r.get("kind") == "strategy_choice"), None)
            if choice is None:
                raise DecisionError("SELECTION_REQUIRED", bundle_id)
            if not if_match:
                raise DecisionError("IF_MATCH_REQUIRED")
            if if_match != choice["sha256"]:
                raise DecisionError("CHOICE_CHANGED")
            done = next((r for r in mine if r.get("kind") == "strategy_resolved"), None)
            if done is not None:
                if done.get("status") == status and done.get("resolution_note", "") == str(resolution.get("note", "")):
                    return done
                raise DecisionError("ALREADY_RESOLVED")
            return None

        def record(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
            choice = next(r for r in rows if r.get("bundle_id") == bundle_id and r.get("kind") == "strategy_choice")
            return {"kind": "strategy_resolved", "authority": PLAN_ONLY, "seq": len(rows) + 1, "bundle_id": bundle_id,
                    "option_id": choice["option_id"], "status": status, "choice_sha256": choice["sha256"],
                    "resolution_note": str(resolution.get("note", ""))}

        self._rows(self.decisions)
        return self.decisions.append(record, existing=existing)

    def verify(self) -> Dict[str, Any]:
        return {"proposals": self.proposals.verify(), "decisions": self.decisions.verify()}


# ---------------------------------------------------------------------------
# 5. Receipt, HTML and CLI
# ---------------------------------------------------------------------------

def build_receipt(cfg: Mapping[str, Any], result: Mapping[str, Any]) -> Dict[str, Any]:
    prov = cfg["_config_provenance"]
    return {"kind": "decision_cmd_receipt", "authority": PLAN_ONLY, "orders_submitted": False,
            "config_sha256": prov["config_sha256"], "input_sha256": prov["input_sha256"],
            "effective_sha256": prov["effective_sha256"], "bundle_id": result["bundle"]["bundle_id"],
            "proposal_sha256": result["bundle"]["proposal_sha256"],
            "outputs": {"plan_sha256": sha256_doc(result)}}


def render_html(result: Mapping[str, Any], template_path: Path = ASSET_HTML) -> str:
    template = template_path.read_text(encoding="utf-8")
    if template.count(DATA_SLOT) != 1:
        raise DecisionError("HTML_TEMPLATE_INVALID", "data slot missing")
    payload = json.dumps(jsonable(result), ensure_ascii=False, sort_keys=True)
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    title = html_lib.escape(str(result["bundle"]["bundle_id"]))
    return template.replace(DATA_SLOT, DATA_SLOT.replace("{}", payload)).replace("<!--BUNDLE_ID-->", title)


def _write_out_dir(out_dir: Path, files: Mapping[str, str]) -> Dict[str, str]:
    if out_dir.exists():
        raise DecisionError("OUT_DIR_EXISTS", out_dir.name)
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{out_dir.name}.", dir=str(out_dir.parent)))
    digests = {}
    for name, text in sorted(files.items()):
        raw = text.encode("utf-8")
        (stage / name).write_bytes(raw)
        digests[name] = hashlib.sha256(raw).hexdigest()
    os.replace(stage, out_dir)
    return digests


def _gate_receipt(cfg: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    gate = cfg["receipt_gate"]
    receipt = (cfg.get("decision_input") or {}).get("pre_action_receipt")
    if receipt is None:
        if gate.get("required"):
            raise DecisionError("PRE_ACTION_RECEIPT_REQUIRED")
        return None
    now = _ts(cfg["decision_input"]["pulse"]["now"], "now")
    try:
        return validate_pre_action_receipt_gate(receipt, passing_verdicts=gate["passing_verdicts"],
                                                hard_block_verdict=gate["hard_block_verdict"], now_utc=now,
                                                max_age_minutes=int(gate["max_age_minutes"]),
                                                max_future_skew_minutes=int(gate["max_future_skew_minutes"]))
    except DomainStoreError as exc:
        raise DecisionError(exc.code, exc.detail) from exc


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos decision-cmd", description=__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    parser.add_argument("command", choices=("score", "plan", "select", "resolve", "verify-ledger", "pulse", "render-html"))
    parser.add_argument("--out-dir", type=Path, help="plan: write plan.json/receipt.json into a new directory")
    parser.add_argument("--out", type=Path, help="render-html: output HTML path")
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json")
        cfg = resolve_locked_config(args.config_json, args.input_json, args.manual_set, expected_kind=CONFIG_KIND,
                                    allow_new_top_keys=("selection", "resolution", "decision_input"))
        require_plan_only(cfg, "config")
        ledger_dir = (cfg.get("ledger") or {}).get("dir")
        ledger = DecisionLedger(ledger_dir) if ledger_dir else None
        cmd = args.command
        if cmd in ("select", "resolve", "verify-ledger") and ledger is None:
            raise DecisionError("LEDGER_DIR_REQUIRED", "--set ledger.dir=<path>")
        if cmd == "score":
            inp = cfg["decision_input"]
            weights = validate_source_weights(cfg["consensus"]["weights_pct"], cfg["source_weight_bounds"],
                                              sum_must_equal=cfg["consensus"]["sum_must_equal"],
                                              no_inference_time_reweighting=cfg["consensus"].get("no_inference_time_reweighting"))
            universe = sorted(set(inp.get("universe") or []) | {str(p["asset"]) for p in inp.get("positions") or []})
            out: Dict[str, Any] = {"authority": PLAN_ONLY, "consensus": score_consensus(
                inp.get("votes") or [], weights, as_of=str(inp["as_of"]),
                max_source_age_days=int(cfg["consensus"]["max_source_age_days"]),
                value_range_pct=cfg["consensus"]["value_range_pct"],
                source_clamps_pct=cfg["consensus"].get("source_clamps_pct") or {}, universe=universe)}
        elif cmd == "pulse":
            out = {"authority": PLAN_ONLY, "pulse": evaluate_pulse(cfg["decision_input"]["pulse"], cfg["pulse"])}
        elif cmd in ("plan", "render-html"):
            gate = _gate_receipt(cfg)
            result = build_plan(cfg)
            result["pre_action_gate"] = gate
            receipt = build_receipt(cfg, result)
            if ledger is not None:
                receipt["proposal_row_sha256"] = ledger.propose(result["bundle"])["sha256"]
            if cmd == "render-html":
                if args.out is None:
                    raise DecisionError("OUT_REQUIRED", "--out")
                html_text = render_html(result)
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(html_text, encoding="utf-8", newline="\n")
                out = {"authority": PLAN_ONLY, "html": args.out.name,
                       "html_sha256": hashlib.sha256(html_text.encode("utf-8")).hexdigest(), "receipt": receipt}
            else:
                out = {**result, "receipt": receipt}
                if args.out_dir is not None:
                    files = {"plan.json": json.dumps(jsonable(result), ensure_ascii=False, indent=2, sort_keys=True) + "\n"}
                    files["receipt.json"] = json.dumps(jsonable({**receipt, "files": {
                        "plan.json": hashlib.sha256(files["plan.json"].encode("utf-8")).hexdigest()}}),
                        ensure_ascii=False, indent=2, sort_keys=True) + "\n"
                    out = {"authority": PLAN_ONLY, "out_dir": args.out_dir.name,
                           "files": _write_out_dir(args.out_dir, files), "receipt": receipt}
        elif cmd == "select":
            out = {"authority": PLAN_ONLY, "row": ledger.select(cfg.get("selection") or {},
                                                               max_note_chars=int(cfg["ledger"]["max_custom_note_chars"]))}
        elif cmd == "resolve":
            out = {"authority": PLAN_ONLY, "row": ledger.resolve(cfg.get("resolution") or {})}
        else:
            verdict = ledger.verify()
            out = {"authority": PLAN_ONLY, "ok": verdict["proposals"]["ok"] and verdict["decisions"]["ok"], **verdict}
        print(json.dumps(jsonable(out), ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if out.get("ok", True) else 2
    except (ConfigRefusal, DecisionError, CalibrationError, LedgerError, tb.TrancheError) as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail, "authority": PLAN_ONLY}), file=sys.stderr)
        return 2
    except KeyError as exc:
        print(json.dumps({"ok": False, "code": "CONFIG_KEY_MISSING", "detail": str(exc), "authority": PLAN_ONLY}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
