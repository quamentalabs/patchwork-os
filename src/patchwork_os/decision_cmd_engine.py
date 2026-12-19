# SPDX-License-Identifier: Apache-2.0
"""Domain-agnostic quantitative decision CMD: consensus, capacity, paired tranches, 5 strategies.

Pipeline (``plan`` subcommand; every artifact carries ``authority: "plan_only"`` and the
receipt always states ``orders_submitted: false`` - this module never executes anything)::

    N-source consensus  ->  dual-engine allocate basket  ->  pulse regime ratchet
        ->  minimum-retain capacity pool  ->  equal or capacity-weighted basket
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
  Phase inputs and ``session_id`` are matched exactly (no trimming, ``PHASE_INPUT_INVALID`` /
  ``SESSION_ID_INVALID``), and with ``ledger.dir`` every evaluated pulse of a session is checkpointed
  in ``pulses.jsonl``: a later pulse of the same session can never lower the reserve percentage,
  the reserved amount or the phase, so it can never expand the risk pool.
* **Final amounts** - every option is rechecked on its realized per-asset amounts
  (:func:`patchwork_os.tranche_binpack.verify_final_amounts`): reduce totals within
  ``caps_after_rules``, group shares within the cap, and for the barbell the buffer keeps at least
  ``reserve_pct`` of the realized proceeds.  A violating option is blocked, never recommended.
  A blocked option's effective tranches carry zero budget and no amounts; its would-be plan is
  kept apart under ``blocked_preview``.
* **Preview vs persisted** - a plan run without a ledger is a preview (``persistence.persisted:
  false``); the HTML viewer only builds a selection document for a persisted proposal row.
* **Ledger** - ``proposals.jsonl`` and ``decisions.jsonl`` are SHA-256 hash chains via
  :class:`patchwork_os.hash_chain_ledger.HashChainLedger`; selections and resolutions are
  idempotent and guarded by revision, proposal digest and ``If-Match``.

CLI (``config-json < input-json < --set``)::

    python -m patchwork_os.decision_cmd_engine --config-json config/decision_cmd.example.json plan
    ... score | plan [--out-dir DIR] | select | resolve | verify-ledger | pulse | render-html --out FILE
    ... record-delta | resolve-deadline
"""
from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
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
PHASE_ORDER = {"pre": 0, "active": 1, "post": 2, "skipped": 3}
SESSION_PHASE_INPUTS = ("pre", "active", "post", "closed")
SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
PREVIEW_ONLY = "preview_only_not_selectable"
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


def _bounded(bounds: Mapping[str, Any], key: str, value: Any) -> Decimal:
    lo, hi = (_d(v, key) for v in bounds[key])
    number = _d(value, key)
    if not lo <= number <= hi:
        raise DecisionError("POLICY_OUT_OF_BOUNDS", key)
    return number


def _delta_policy(cfg: Mapping[str, Any]) -> tuple[Decimal, int]:
    band = _bounded(cfg["decision_bounds"], "incremental_auto_apply_delta_pct", cfg["incremental_auto_apply_delta_pct"])
    timeout = cfg["operator_choice_timeout_minutes"]
    _bounded(cfg["decision_bounds"], "operator_choice_timeout_minutes", timeout)
    if type(timeout) is not int or type(cfg["require_pre_step_delta"]) is not bool:
        raise DecisionError("DELTA_POLICY_INVALID")
    return band, timeout


def _utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _delta_totals(changes: Sequence[Decimal]) -> tuple[Decimal, Decimal, Decimal]:
    """Return the signed change, gross movement and one-way turnover."""
    # Keep every decimal place plus room for carries, even just above the band.
    with localcontext() as ctx:
        high = max((d.adjusted() for d in changes), default=0)
        low = min((d.as_tuple().exponent for d in changes), default=0)
        ctx.prec = max(ctx.prec, high - low + 1 + len(str(len(changes))))
        increases = sum((d for d in changes if d > 0), Decimal(0))
        decreases = sum((-d for d in changes if d < 0), Decimal(0))
        return increases - decreases, increases + decreases, max(increases, decreases)


def evaluate_pre_step_delta(cfg: Mapping[str, Any], prior_plan: Mapping[str, Any],
                            proposed_deltas: Any, hard_stop_reasons: Sequence[str], *,
                            observed_utc: Any, window_utc: Any) -> Dict[str, Any]:
    """Evaluate signed percentage changes against the previous plan. No action is submitted."""
    require_plan_only(cfg, "config")
    band, timeout = _delta_policy(cfg)
    observed = _ts(observed_utc, "observed_utc")
    window = _ts(window_utc, "window_utc")
    if observed > window:
        raise DecisionError("DELTA_FUTURE")
    if not isinstance(hard_stop_reasons, (list, tuple)) or not all(
            isinstance(r, str) and r.strip() for r in hard_stop_reasons):
        raise DecisionError("HARD_STOP_REASONS_INVALID")
    bundle = prior_plan.get("bundle", prior_plan)
    if "authority" in bundle:
        require_plan_only(bundle, "prior_plan")
    # Accept an aggregate, an item-to-change mapping, or a sequence of signed changes.
    if isinstance(proposed_deltas, Mapping):
        proposed_deltas = list(proposed_deltas.values())
    elif not isinstance(proposed_deltas, (list, tuple)):
        proposed_deltas = [proposed_deltas]
    changes = [_d(v.get("delta_pct") if isinstance(v, Mapping) else v, "delta_pct") for v in proposed_deltas]
    aggregate, gross, turnover = _delta_totals(changes)
    if hard_stop_reasons:
        verdict = "HOLD_OR_REVISE"
    elif turnover <= band:
        verdict = "AUTO_APPLY_WITHIN_BAND"
    else:
        verdict = "OPERATOR_CHOICE_REQUIRED"
    choice = verdict == "OPERATOR_CHOICE_REQUIRED"
    return jsonable({
        "kind": "pre_step_delta", "authority": PLAN_ONLY,
        "bundle_id": bundle.get("bundle_id"), "proposal_sha256": bundle.get("proposal_sha256"),
        "revision": bundle.get("revision"), "observed_utc": _utc(observed), "window_utc": _utc(window),
        "deltas_pct": changes, "aggregate_delta_pct": aggregate, "hard_stop_reasons": list(hard_stop_reasons),
        "net_delta": aggregate.copy_abs(), "gross_abs_delta": gross, "turnover_delta": turnover,
        "incremental_auto_apply_delta_pct": band.normalize(), "operator_choice_timeout_minutes": timeout,
        "verdict": verdict, "auto_apply_authorized": verdict == "AUTO_APPLY_WITHIN_BAND",
        "requires_operator_choice": choice,
        "choice_deadline_utc": _utc(window - timedelta(minutes=timeout)) if choice else None,
    })


def highest_roi_option(options: Sequence[Mapping[str, Any]], baseline: str) -> str:
    """Rank only the selectable leaders, using the baseline solely to break a three-way tie."""
    eligible = [o for o in options if o.get("selectable") is True]
    if not eligible:
        raise DecisionError("NO_SELECTABLE_OPTION")

    def rank(option: Mapping[str, Any]) -> tuple:
        values = tuple(_d(option.get(k), k) for k in ("score", "risk_containment", "long_roi"))
        if not all(0 <= x <= 100 for x in values):
            raise DecisionError("FACET_VALUE_INVALID")
        oid = option["option_id"]
        return (*(-x for x in values), oid != baseline, oid)

    return min(eligible, key=rank)["option_id"]


def _require_clearance(evidence: str, actor: str) -> None:
    if not all(isinstance(value, str) and value.strip() for value in (evidence, actor)):
        raise DecisionError("HARD_STOP_CLEARANCE_INVALID")


def _delta_window(rows: Iterable[Dict[str, Any]], proposal: Mapping[str, Any], window_utc: str
                  ) -> tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """Replay one window in append order. A clearance never replaces an observation."""
    latest = held_at_latest = pending = None
    for row in rows:
        if (row.get("bundle_id") != proposal["bundle_id"] or row.get("proposal_sha256") != proposal["proposal_sha256"]
                or row.get("window_utc") != window_utc):
            continue
        if row.get("kind") == "pre_step_delta":
            latest = row
            held_at_latest = pending
            if row.get("hard_stop_reasons"):
                pending = row["sha256"]
        elif row.get("kind") == "hard_stop_clearance":
            _require_clearance(row.get("clearance_evidence"), row.get("actor"))
            if pending is None or row.get("stop_sha256") != pending:
                raise DecisionError("HARD_STOP_CLEARANCE_INVALID")
            pending = None
    return latest, held_at_latest, pending


def _apply_pending_stop(delta: Dict[str, Any], pending: Optional[str]) -> Dict[str, Any]:
    """Keep the observed reasons distinct from a hold inherited from an earlier row."""
    if pending is None or delta["hard_stop_reasons"]:
        return delta
    return {**delta, "held_by_sha256": pending, "verdict": "HOLD_OR_REVISE",
            "auto_apply_authorized": False, "requires_operator_choice": False, "choice_deadline_utc": None}


def resolve_choice_at_deadline(store: Optional[DecisionLedger], bundle_id: str, window_utc: Any,
                               delta_record: Optional[Mapping[str, Any]], cfg: Mapping[str, Any], *,
                               now_utc: Any) -> Dict[str, Any]:
    """Resolve a fresh observation against a persisted proposal without writing a choice."""
    _delta_policy(cfg)
    now, window = _ts(now_utc, "now_utc"), _ts(window_utc, "window_utc")
    if now > window:
        raise DecisionError("DEADLINE_WINDOW_EXPIRED")
    if store is None:
        raise DecisionError("DELTA_STORE_REQUIRED")
    if not isinstance(delta_record, Mapping) or not delta_record.get("observed_utc"):
        raise DecisionError("DELTA_OBSERVATION_REQUIRED")
    observed = _ts(delta_record["observed_utc"], "observed_utc")
    if observed > now:
        raise DecisionError("DELTA_FUTURE")
    max_age = _d(cfg["receipt_gate"]["max_age_minutes"], "max_age_minutes")
    if _d((now - observed).total_seconds(), "age") > max_age * 60:
        raise DecisionError("DELTA_STALE")
    proposal = store._latest_proposal(bundle_id)
    latest, held_at_latest, pending = _delta_window(store._rows(store.deltas), proposal, _utc(window))
    is_latest = latest is not None and canonical_bytes(latest) == canonical_bytes(jsonable(delta_record))
    if cfg["require_pre_step_delta"] and not is_latest:
        raise DecisionError("DELTA_LEDGER_MISMATCH")
    expected = evaluate_pre_step_delta(cfg, proposal, delta_record.get("deltas_pct"),
                                       delta_record.get("hard_stop_reasons"), observed_utc=observed, window_utc=window)
    # Validate the immutable observation as recorded, then apply the current hold.
    recorded = _apply_pending_stop(expected, held_at_latest) if is_latest else expected
    if canonical_bytes(_strip_chain(delta_record)) != canonical_bytes(recorded):
        raise DecisionError("DELTA_LEDGER_MISMATCH")
    expected = _apply_pending_stop(expected, pending)
    result = {"authority": PLAN_ONLY, "bundle_id": bundle_id, "status": expected["verdict"],
              "option_id": None, "auto_apply_authorized": expected["auto_apply_authorized"]}
    history = [r for r in store._rows(store.decisions) if r.get("bundle_id") == bundle_id]
    choice = next((r for r in history if r.get("kind") == "strategy_choice"), None)
    for row in history:
        if row.get("kind") == "strategy_resolved":
            if choice is None or row.get("choice_sha256") != choice["sha256"]:
                raise DecisionError("CHOICE_CHANGED")
            raise DecisionError("ALREADY_RESOLVED")
    if not expected["requires_operator_choice"]:
        return result
    deadline = _ts(expected["choice_deadline_utc"], "choice_deadline_utc")
    if choice is not None:
        chosen = _ts(choice["utc"], "choice.utc")
        if chosen <= now and chosen < deadline:
            if (choice.get("proposal_sha256") != proposal["proposal_sha256"]
                    or choice.get("revision") != proposal["revision"]
                    or not any(o["option_id"] == choice["option_id"] and o["selectable"] for o in proposal["options"])):
                raise DecisionError("PROPOSAL_CHANGED")
            return {**result, "status": "operator_selected", "option_id": choice["option_id"]}
    if now < deadline:
        return {**result, "choice_deadline_utc": expected["choice_deadline_utc"]}
    candidates = []
    for option in proposal["options"]:
        if not option["selectable"]:
            continue
        facets = option.get("facets", [])
        if [f["facet"] for f in facets] != [axis["id"] for axis in cfg["radar_axes"]]:
            raise DecisionError("PROPOSAL_AXES_MISMATCH")
        scores = {f["facet"]: _d(f["value"], f["facet"]) for f in facets}
        weights = [_d(f["weight"], "weight") for f in facets]
        computed = score_facets(list(scores.values()), weights, cfg)
        if computed["score"] != _d(option["score"], "score"):
            raise DecisionError("STRATEGY_COMPUTED_MISMATCH")
        candidates.append({**option, "risk_containment": scores["risk_containment"], "long_roi": scores["long_roi"]})
    winner = highest_roi_option(candidates, proposal["comparison_option_id"])
    return {**result, "status": "TIMEOUT_FALLBACK_HIGHEST_ROI", "option_id": winner}


def validate_execution_gate(cfg: Mapping[str, Any], bundle_id: str, *, store: Optional[DecisionLedger] = None,
                            delta_record: Optional[Mapping[str, Any]], window_utc: Any, now_utc: Any) -> Dict[str, Any]:
    """A required pre-step check must be resolved and bound to the current plan."""
    result = resolve_choice_at_deadline(store, bundle_id, window_utc, delta_record, cfg, now_utc=now_utc)
    if result["status"] in ("HOLD_OR_REVISE", "OPERATOR_CHOICE_REQUIRED"):
        raise DecisionError(result["status"])
    return result


def validate_ratchet_levels(levels: Sequence[Any]) -> List[Decimal]:
    out = [_d(x, "ratchet_level") for x in levels]
    if not out or any(not (Decimal(0) <= x <= Decimal(100)) for x in out) or any(b < a for a, b in zip(out, out[1:])):
        raise DecisionError("PULSE_RATCHET_INVALID", str(levels))
    return out


def validate_session_id(value: Any) -> Optional[str]:
    """Exact session identifier or ``None``; whitespace or any non-canonical form is refused, never trimmed.

    Trimming would let ``" SESSION_1 "`` and ``"SESSION_1"`` look like the same session to a person while
    being two ratchet keys to a naive store; refusing keeps one spelling per session.
    """
    if value is None:
        return None
    if not isinstance(value, str) or not SESSION_ID_RE.fullmatch(value):
        raise DecisionError("SESSION_ID_INVALID", "session_id must match " + SESSION_ID_RE.pattern)
    return value


def session_key(session_id: str) -> str:
    """Ratchet key of a validated session id (case-insensitive, so case variants share one ratchet)."""
    return session_id.casefold()


def determine_phase(session_phase: Any, now: datetime, cutoff: datetime) -> str:
    if not isinstance(session_phase, str) or session_phase not in SESSION_PHASE_INPUTS:
        raise DecisionError("PHASE_INPUT_INVALID", f"session_phase={session_phase!r}")
    if session_phase == "closed":
        return "skipped"
    if session_phase == "pre":
        return "pre"
    if session_phase == "post" or now > cutoff:
        return "post"
    return "active"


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


def resolve_stale_pre_window_alert(close_alerts: Any, close_confirmed: bool, close_positive: bool,
                                   pre_window_alert: bool, mode: str = "superseded_by_close") -> Dict[str, bool]:
    """Only explicit clear close evidence can supersede a previous alert."""
    if mode not in ("superseded_by_close", "carry_forward"):
        raise DecisionError("PRE_WINDOW_ALERT_MODE_INVALID")
    if type(pre_window_alert) is not bool:
        raise DecisionError("PRE_WINDOW_ALERT_INVALID")
    clear = ((type(close_alerts) is int and close_alerts == 0)
             or (isinstance(close_alerts, (list, tuple)) and not close_alerts))
    superseded = (pre_window_alert and mode == "superseded_by_close" and close_confirmed is True
                  and close_positive is True and clear)
    return {"pre_window_alert": pre_window_alert and not superseded, "superseded_pre_window_alert": superseded}


def evaluate_pulse(pulse: Mapping[str, Any], rules: Mapping[str, Any], *,
                   session_state: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Evaluate one pulse; ``session_state`` is the ledger-held ratchet of the same session (or ``None``).

    The input ``prior_phase`` and the ledger-held phase both bound the new phase; the ledger-held
    reserve percentage and reserved amount floor the new ones, so the risk pool can only shrink
    within a session.
    """
    levels = validate_ratchet_levels(rules["ratchet_levels_pct"])
    session_id = validate_session_id(pulse.get("session_id"))
    if session_state is not None and session_id is None:
        raise DecisionError("SESSION_ID_REQUIRED", "a ledger-held session ratchet needs pulse.session_id")
    phase = determine_phase(pulse.get("session_phase"), _ts(pulse.get("now"), "now"),
                            _ts(pulse.get("execution_cutoff"), "execution_cutoff"))
    prior = pulse.get("prior_phase")
    if prior is not None and (not isinstance(prior, str) or prior not in PHASE_ORDER):
        raise DecisionError("PHASE_INPUT_INVALID", f"prior_phase={prior!r}")
    held_phase = (session_state or {}).get("phase")
    for bound in (prior, held_phase):
        if bound is not None and PHASE_ORDER[phase] < PHASE_ORDER[str(bound)]:
            raise DecisionError("PHASE_REGRESSION_REFUSED", f"{bound} -> {phase}")
    held_pct = (session_state or {}).get("reserve_pct")
    held_reserved = (session_state or {}).get("reserved")
    session_info: Dict[str, Any] = {
        "session_id": session_id,
        "ratchet": "ledger" if session_state is not None else ("unbound_no_ledger" if session_id else "none"),
        "prior_rows": int((session_state or {}).get("rows", 0)),
        "held_phase": held_phase,
        "held_reserve_pct": None if held_pct is None else _d(held_pct, "held_reserve_pct"),
        "reserve_held_by_session": False,
    }
    if phase == "skipped":
        floor = levels[-1] if held_pct is None else max(levels[-1], _d(held_pct, "held_reserve_pct"))
        return {"phase": phase, "checkpoint_mode": "skipped_closed_session", "reserve_pct": floor,
                "session": session_info}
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
    prior_alert = resolve_stale_pre_window_alert(
        pulse.get("close_alerts"), pulse.get("close_confirmed"), pulse.get("close_positive"),
        pulse.get("pre_window_alert", False), rules["pre_window_alert_mode"])
    if prior_alert["pre_window_alert"]:
        alerts.append({"asset": None, "gap_pct": None, "severity": "high", "event": "PRE_WINDOW_ALERT"})
    guard_pct = levels[min(len(triggered) + int(prior_alert["pre_window_alert"]), len(levels) - 1)]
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
    computed_pct = floor_pct
    if held_pct is not None and _d(held_pct, "held_reserve_pct") > floor_pct:
        floor_pct = _d(held_pct, "held_reserve_pct")
        session_info["reserve_held_by_session"] = True
    reserve_ledger = dict(pulse.get("reserve_ledger") or {})
    if held_reserved is not None:
        reserve_ledger["previous_reserved"] = max(_d(reserve_ledger.get("previous_reserved", 0), "previous_reserved"),
                                                  _d(held_reserved, "held_reserved"))
    return {
        "phase": phase,
        "checkpoint_mode": {"pre": "pre_plan_only", "active": "active_plan_only", "post": "observe_only_post_cutoff"}[phase],
        **prior_alert, "triggered_guards": triggered, "alerts": alerts, "alert_count": len(alerts),
        "missing_guards": missing, "alert_level": alert_level, "regime": regime, "regime_stance": stance,
        "guard_reserve_pct": guard_pct, "computed_reserve_pct": computed_pct, "reserve_pct": floor_pct,
        "reserve": monotone_reserve(floor_pct, reserve_ledger),
        "session": session_info,
    }


# ---------------------------------------------------------------------------
# 3. Five-strategy radar selector
# ---------------------------------------------------------------------------

def score_facets(values: Sequence[Decimal], weights: Sequence[Decimal], cfg: Mapping[str, Any]) -> Dict[str, Any]:
    if len(values) != 5 or len(weights) != len(values) or any(w <= 0 for w in weights):
        raise DecisionError("FACET_WEIGHTS_INVALID")
    if not all(0 <= v <= 100 for v in values):
        raise DecisionError("FACET_VALUE_INVALID")
    total_w = sum(weights, Decimal(0))
    raw = sum((v * w for v, w in zip(values, weights)), Decimal(0)) / total_w
    score = min(max(tb.round_half_up(raw, 1), Decimal(0)), Decimal(100))
    tier = next((name for name, floor in cfg["tiers"] if score >= _d(floor, "tier")), cfg["tier_floor"])
    strength = next((int(level) for level, floor in cfg["strength"] if score >= _d(floor, "strength")), int(cfg["strength_floor"]))
    return {"score": score, "tier": tier, "strength": strength}


def score_telemetry(sample: Mapping[str, Any]) -> Dict[str, Decimal]:
    """Convert measured benefit, capacity and duration ratios to comparable percentages."""
    if not isinstance(sample, Mapping):
        raise DecisionError("TELEMETRY_INVALID")

    def ratio(numerator: str, denominator: str, *, inverse: bool = False) -> Decimal:
        value, base = _d(sample.get(numerator), numerator), _d(sample.get(denominator), denominator)
        if base <= 0:
            raise DecisionError("TELEMETRY_BASE_INVALID", denominator)
        pct = max(Decimal(0), min(Decimal(100), value * 100 / base))
        return tb.round_half_up(100 - pct if inverse else pct, 2)

    return {"short_roi": ratio("short_gain", "cost"), "long_roi": ratio("long_gain", "cost"),
            "risk_containment": ratio("risk_used", "risk_budget", inverse=True),
            "counter_limit": ratio("limits_covered", "limits_total"),
            "rollback_agility": ratio("rollback_duration", "rollback_window", inverse=True)}


def _facets_for(option_id: str, cfg: Mapping[str, Any], overrides: Mapping[str, Any]) -> List[Dict[str, Any]]:
    axes = cfg["radar_axes"]
    src = overrides.get(option_id)
    if src is None:
        telemetry = cfg["decision_input"].get("strategy_telemetry")
        if not isinstance(telemetry, Mapping):
            raise DecisionError("TELEMETRY_INVALID")
        scores = score_telemetry(telemetry.get(option_id))
        if len(axes) != len(scores) or {a["id"] for a in axes} != set(scores):
            raise DecisionError("FACET_AXES_INVALID")
        src = {"values": [scores[a["id"]] for a in axes], "basis": "measured",
               "reason": "Measured benefit, risk use, coverage and rollback ratios"}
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


def exposure_guard(regime: str, guarded: bool, reduced: Mapping[str, Any], allocated: Mapping[str, Any],
                   sensitivity: Mapping[str, Any], cfg: Mapping[str, Any], *,
                   buffer_assets: Iterable[str] = ()) -> Dict[str, Any]:
    """Compare both equal and funded means on positive, non-reserve allocations."""
    rules = cfg["risk_expansion_guard"]
    return _measure_exposure(regime, guarded, reduced, allocated, sensitivity, rules,
                             set(buffer_assets) | set(cfg["buffer_assets"]))


def _measure_exposure(regime: str, guarded: bool, reduced: Mapping[str, Any], allocated: Mapping[str, Any],
                      sensitivity: Mapping[str, Any], rules: Mapping[str, Any], excluded: set[str]) -> Dict[str, Any]:
    strict = _bounded(rules["bounds"], "max_stress_exposure_delta", rules["max_stress_exposure_delta"])
    normal = _bounded(rules["bounds"], "max_normal_exposure_delta", rules["max_normal_exposure_delta"])
    if not 0 <= strict <= normal:
        raise DecisionError("EXPOSURE_BOUNDS_INVALID")
    active = regime != "NORMAL" or guarded is not False
    ceiling = strict if active else normal

    def funded(amounts: Mapping[str, Any]) -> Dict[str, Decimal]:
        values = {a: _d(v, a) for a, v in amounts.items() if a not in excluded}
        if any(v < 0 for v in values.values()):
            raise DecisionError("EXPOSURE_AMOUNT_INVALID")
        return {a: v for a, v in values.items() if v > 0}

    source, target = funded(reduced), funded(allocated)
    if not target:
        return {"ok": True, "reason": None, "ceiling": ceiling, "simple_delta": 0, "weighted_delta": 0}
    if any(sensitivity.get(a) is None for a in source.keys() | target.keys()):
        return {"ok": False, "reason": "SENSITIVITY_COVERAGE_INCOMPLETE", "ceiling": ceiling}

    def means(amounts: Mapping[str, Decimal]) -> tuple[Decimal, Decimal]:
        if not amounts:
            return Decimal(0), Decimal(0)
        vals = {a: _d(sensitivity[a], a) for a in amounts}
        return (sum(vals.values()) / len(vals),
                sum(vals[a] * v for a, v in amounts.items()) / sum(amounts.values()))

    before, after = means(source), means(target)
    simple, weighted = after[0] - before[0], after[1] - before[1]
    reason = None
    if max(simple, weighted) > ceiling:
        reason = "EXPOSURE_DELTA_EXCEEDED"
    elif active and any(_d(sensitivity[a], a) < _d(rules["low_sensitivity_below"], "low") for a in source) and any(
            _d(sensitivity[a], a) > _d(rules["high_sensitivity_above"], "high") for a in target):
        reason = "LOW_TO_HIGH_SENSITIVITY_SWAP"
    return {"ok": reason is None, "reason": reason, "ceiling": ceiling,
            "simple_delta": simple, "weighted_delta": weighted}


def risk_expansion_blocked(regime: str, reserve_pct: Decimal, reduce_assets: Sequence[str], allocate_assets: Sequence[str],
                           sensitivity: Mapping[str, Any], rules: Mapping[str, Any], *,
                           reduce_amounts: Optional[Mapping[str, Any]] = None,
                           allocate_amounts: Optional[Mapping[str, Any]] = None,
                           buffer_assets: Iterable[str] = (), guarded: bool = False) -> Optional[str]:
    """Use funded totals when supplied. A list-only caller gets equal weights."""
    active = guarded or regime in rules["active_regimes"] or reserve_pct >= _d(
        rules["active_reserve_pct_at_least"], "active_reserve")
    reduced = dict.fromkeys(reduce_assets, 1) if reduce_amounts is None else reduce_amounts
    allocated = dict.fromkeys(allocate_assets, 1) if allocate_amounts is None else allocate_amounts
    return _measure_exposure(regime, active, reduced, allocated, sensitivity, rules, set(buffer_assets))["reason"]


def _plan_guard(cfg: Mapping[str, Any], regime: str, reserve_pct: Decimal,
                tranches: Sequence[Mapping[str, Any]], guarded: bool) -> Dict[str, Any]:
    rules = cfg["risk_expansion_guard"]
    active = guarded or regime in rules["active_regimes"] or reserve_pct >= _d(
        rules["active_reserve_pct_at_least"], "active_reserve")
    red = tb.tranche_totals(tranches, "reduce_amounts")
    alloc = tb.tranche_totals(tranches, "allocate_amounts")
    result = exposure_guard(regime, active, red, alloc, cfg["decision_input"].get("sensitivity") or {}, cfg)
    if regime == "UNKNOWN" and any(v > 0 and a not in cfg["buffer_assets"] for a, v in alloc.items()):
        return {**result, "ok": False, "reason": "REGIME_UNKNOWN"}
    return result


def _guard_targets(cfg: Mapping[str, Any]) -> Sequence[str]:
    targets = cfg["risk_expansion_guard"]["applies_to"]
    required = {cfg["strategy_ids"][k] for k in ("allocate", "rotation", "barbell")}
    if (not isinstance(targets, list) or not all(isinstance(item, str) for item in targets)
            or len(targets) != len(required) or set(targets) != required):
        raise DecisionError("EXPOSURE_TARGETS_INVALID")
    return targets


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
            if opt["plan"].get("tranches") != opt.get("tranches"):
                raise DecisionError("STRATEGY_TRANCHES_MISMATCH", opt["option_id"])
            try:
                tb.validate_paired_plan(opt["plan"], action=cfg["paired_tranche_action"],
                                        execution_order=cfg["paired_execution_order"])
            except tb.TrancheError as exc:
                raise DecisionError("STRATEGY_" + exc.code, opt["option_id"]) from exc
        if opt.get("kind") != "hold":
            _validate_effective_amounts(bundle, opt, cfg)
    recommended = next((o for o in options if o.get("option_id") == bundle.get("recommended_option_id")), None)
    if recommended is None or not recommended.get("selectable"):
        raise DecisionError("STRATEGY_RECOMMENDED_NOT_SELECTABLE", str(bundle.get("recommended_option_id")))
    return {"ok": True, "options": len(options)}


def _validate_effective_amounts(bundle: Mapping[str, Any], opt: Mapping[str, Any], cfg: Mapping[str, Any]) -> None:
    """Blocked options must be zeroed; selectable ones must pass the final-amount limits recorded in the bundle."""
    tranches = list(opt.get("tranches") or [])
    if not opt.get("selectable"):
        dirty = _d(opt.get("turnover_pct", 0), "turnover") != 0 or opt.get("targets", {}).get("reduce") \
            or opt.get("targets", {}).get("allocate") or any(
                _d(t.get("budget_pct", 0), "budget") != 0 or t.get("reduce_amounts") or t.get("allocate_amounts")
                or t.get("assets") for t in tranches)
        if dirty or not opt.get("budgets_zeroed"):
            raise DecisionError("STRATEGY_BLOCKED_NOT_ZEROED", str(opt.get("option_id")))
        return
    limits = bundle.get("limits")
    if not isinstance(limits, Mapping):
        raise DecisionError("STRATEGY_LIMITS_REQUIRED", "bundle.limits")
    reserve_pct = _d(bundle.get("reserve_pct", 0), "reserve_pct")
    if opt["option_id"] in _guard_targets(cfg):
        guard = _plan_guard(cfg, bundle["regime"], reserve_pct, tranches, bundle["guarded"])
        if not guard["ok"] or jsonable(guard) != jsonable(opt.get("exposure_guard")):
            raise DecisionError("RISK_EXPANSION_BLOCKED", guard["reason"] or "GUARD_MISMATCH")
    barbell = opt.get("option_id") == cfg["strategy_ids"]["barbell"]
    needs_reserve = barbell and bool(limits.get("reserve_assets")) and reserve_pct > 0
    try:
        check = tb.verify_final_amounts(
            tb.tranche_totals(tranches, "reduce_amounts"), tb.tranche_totals(tranches, "allocate_amounts"),
            caps=limits.get("caps_after_rules") or {}, groups=limits.get("groups") or None,
            max_group_share_pct=limits.get("max_group_share_pct"),
            reserve_assets=limits.get("reserve_assets") if needs_reserve else (),
            min_reserve_pct=reserve_pct if needs_reserve else None,
            self_funded=opt.get("kind") == "synergy")
    except tb.TrancheError as exc:
        raise DecisionError("STRATEGY_" + exc.code, str(opt.get("option_id"))) from exc
    if not check["ok"]:
        raise DecisionError("STRATEGY_" + check["violations"][0]["code"], str(opt.get("option_id")))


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


def build_plan(cfg: Mapping[str, Any], rank_fn: Callable[[Mapping[str, Any]], Any] = default_internal_rank, *,
               store: Optional[DecisionLedger] = None,
               session_state: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Run the full plan-only pipeline on the resolved config; returns the bundle and context.

    ``session_state`` is the ledger-held pulse ratchet of ``decision_input.pulse.session_id``
    (:meth:`DecisionLedger.session_state`); ``None`` means no ledger is bound.
    """
    require_plan_only(cfg, "config")
    _delta_policy(cfg)
    if cfg["require_pre_step_delta"] and store is None:
        raise DecisionError("DELTA_STORE_REQUIRED")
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
    pulse = evaluate_pulse(inp["pulse"], cfg["pulse"], session_state=session_state)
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
    mode = cap_cfg["allocation_mode"]
    if mode not in ("equal_weight", "capacity_weighted"):
        raise DecisionError("ALLOCATION_MODE_INVALID")
    weighted = mode == "capacity_weighted"
    slot_floor = _d(cap_cfg["per_slot_floor"], "per_slot_floor") if weighted else Decimal(0)
    ranking = tb.rank_reduce_candidates(positions, caps, allocate_assets=allocate, buffer_assets=buffers,
                                        scores=scores, preference=inp.get("reduce_preference") or [],
                                        min_reducible=cap_table["min_reducible"], tranche_minimum=slot_floor if weighted else tick * count,
                                        protect_score_above=cap_cfg.get("protect_score_above"))
    risk_assets = allocate if reserve_pct < 100 else []
    gross_rotation = tb.required_gross(allocate, 0, None, count, tick) if allocate else Decimal(0)
    if risk_assets or reserve_pct >= 100:
        gross_barbell = tb.required_gross(risk_assets, reserve_pct, buffers[0] if buffers else None, count, tick)
    else:
        gross_barbell = Decimal(0)
    targets = [g for g in (gross_rotation, gross_barbell) if g > 0]
    limit = int(tr_cfg["basket_limit"])
    groups = {str(p["asset"]): str(p["group"]) for p in positions if p.get("group")}
    max_group_share = cap_cfg["max_group_share_pct"] if groups else None
    reserve_assets = buffers[:1]
    independent_total = gross_rotation if gross_rotation > 0 else tick * count
    if weighted:
        by_target = {total: tb.search_capacity_basket(
            ranking["ranked"], caps, [total], basket_limit=limit, per_slot_floor=slot_floor,
            groups=groups, max_group_share_pct=max_group_share)
            for total in sorted(set(targets + [independent_total]), reverse=True)}
        basket = next((b for b in by_target.values() if b["feasible"]), by_target[independent_total])
    else:
        basket = tb.search_equal_weight_basket(ranking["ranked"], caps, targets, basket_limit=limit)
    basket["allocation_mode"] = mode
    reduce_assets = basket["selected"]

    def capped_reduce(total: Decimal) -> tuple[Dict[str, Decimal], List[Dict[str, Any]]]:
        if weighted:
            if not total:
                return {}, []
            return by_target[total]["amounts"], by_target[total]["group_share"]
        legs = _equal_legs(total, reduce_assets)
        if not legs or not groups:
            return legs, []
        return tb.apply_group_share_cap(legs, groups, max_group_share_pct=max_group_share)

    def final_check(tranches: Sequence[Mapping[str, Any]], *, min_reserve_pct: Optional[Decimal] = None,
                    self_funded: bool = False) -> Dict[str, Any]:
        """Limits recomputed on the realized per-asset amounts of the built tranches (not on gross targets)."""
        return tb.verify_final_amounts(
            tb.tranche_totals(tranches, "reduce_amounts"), tb.tranche_totals(tranches, "allocate_amounts"),
            caps=caps, groups=groups or None, max_group_share_pct=max_group_share,
            reserve_assets=reserve_assets if min_reserve_pct is not None else (), min_reserve_pct=min_reserve_pct,
            self_funded=self_funded)

    total_mark = sum((_d(p.get("mark_value", 0), "mark_value") for p in positions), Decimal(0)) or Decimal(1)
    min_leg = tr_cfg["min_leg"]
    ids = cfg["strategy_ids"]
    blocked: Dict[str, str] = {}
    plans: Dict[str, Dict[str, Any]] = {}

    def turnover(amount: Decimal) -> Decimal:
        return tb.round_half_up(amount * 100 / total_mark, 2)

    # S2 independent reduce
    r_legs, group_notes = capped_reduce(independent_total)
    if not r_legs:
        blocked[ids["reduce"]] = "NO_REDUCE_CANDIDATES"
    s2_tranches = tb.single_sided_tranches(r_legs, tranche_count=count, min_leg=min_leg,
                                           action=tb.REDUCE_ONLY_ACTION, times=times) if r_legs else []
    s2_check = final_check(s2_tranches)
    if not s2_check["ok"]:
        blocked.setdefault(ids["reduce"], s2_check["violations"][0]["code"])
    plans[ids["reduce"]] = {"targets": {"reduce": sorted(r_legs), "allocate": []}, "tranches": s2_tranches,
                            "final_check": s2_check, "turnover_pct": turnover(sum(r_legs.values(), Decimal(0)))}
    # S3 independent allocate from buffer funds
    a_legs = {a: tick * count for a in allocate}
    a_total = sum(a_legs.values(), Decimal(0))
    if not allocate:
        blocked[ids["allocate"]] = "NO_ALLOCATE_CANDIDATES"
    elif a_total > _d(inp.get("available_buffer", 0), "available_buffer"):
        blocked[ids["allocate"]] = "STRATEGY_FUNDING_INSUFFICIENT"
    s3_tranches = tb.single_sided_tranches(a_legs, tranche_count=count, min_leg=min_leg,
                                           action=tb.ALLOCATE_ONLY_ACTION, times=times) if a_legs else []
    plans[ids["allocate"]] = {"targets": {"reduce": [], "allocate": sorted(a_legs)}, "tranches": s3_tranches,
                              "final_check": final_check(s3_tranches), "turnover_pct": turnover(a_total)}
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
        cov = tb.coverage(caps, list(legs), gross, allocation_mode=mode, per_slot_floor=slot_floor)
        reason = None
        if not legs or not alloc_legs:
            reason = "PAIRED_TRANCHE_INCOMPLETE"
        elif not cov["sufficient"] or sum(legs.values(), Decimal(0)) < sum(alloc_legs.values(), Decimal(0)):
            reason = "STRATEGY_FUNDING_INSUFFICIENT"
        plan: Dict[str, Any] = {}
        check: Optional[Dict[str, Any]] = None
        min_reserve = reserve_pct if key == "barbell" and reserve_assets and reserve_pct > 0 else None
        if reason is None:
            try:
                plan = tb.plan_paired_tranches(legs, alloc_legs, tranche_count=count, min_leg=min_leg, times=times,
                                               action=cfg["paired_tranche_action"], execution_order=cfg["paired_execution_order"])
            except tb.TrancheError as exc:
                reason = exc.code
        if plan:
            # Recompute reserve share, self-funding, per-asset caps and group shares together on the FINAL
            # post-adjustment amounts; group scaling may have shrunk proceeds below the gross target.
            check = final_check(plan["tranches"], min_reserve_pct=min_reserve, self_funded=True)
            plan["constraints"] = {
                "leg_caps": {a: caps.get(a, Decimal(0)) for a in sorted(legs)},
                "groups": {a: groups[a] for a in sorted(legs) if a in groups},
                "max_group_share_pct": max_group_share,
                "reserve_assets": list(reserve_assets) if min_reserve is not None else [],
                "min_reserve_pct": min_reserve,
            }
            if not check["ok"] and reason is None:
                reason = check["violations"][0]["code"]
        if reason:
            blocked[oid] = reason
        plans[oid] = {"targets": {"reduce": sorted(legs), "allocate": sorted(alloc_legs)}, "plan": plan,
                      "tranches": plan.get("tranches", []), "coverage": cov, "final_check": check,
                      "turnover_pct": turnover(sum(legs.values(), Decimal(0)))}
    guarded = pulse.get("alert_level") != "CLEAR" or inp["pulse"].get("guarded", False) is not False
    for oid in _guard_targets(cfg):
        guard = _plan_guard(cfg, regime, reserve_pct, plans[oid]["tranches"], guarded)
        plans[oid]["exposure_guard"] = guard
        if not guard["ok"]:
            blocked.setdefault(oid, "RISK_EXPANSION_BLOCKED:" + guard["reason"])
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
        elif oid in blocked:
            # Effective amounts of a blocked option are zero; the would-be plan is kept apart as a
            # preview so a viewer can never sum it into a budget or mistake it for a selectable plan.
            preview = {k: v for k, v in plans[oid].items()}
            option.update({"targets": {"reduce": [], "allocate": []}, "tranches": tb.blocked_tranches(count, times),
                           "turnover_pct": Decimal(0), "budgets_zeroed": True,
                           "blocked_preview": {"authority": PREVIEW_ONLY, **preview}})
            if "plan" in preview:
                option["plan"] = {}
        else:
            option.update(plans[oid])
        options.append(option)
    score_map = {o["option_id"]: o["computed"]["score"] for o in options}
    rank_conflict_check(score_map, flags, {o["option_id"]: o["selectable"] for o in options}, ids)
    best = max((o for o in options if o["selectable"]), key=lambda o: o["computed"]["score"])  # stable: first max wins
    bundle_body = {
        "authority": PLAN_ONLY, "revision": int(inp.get("revision", 1)), "as_of": inp["as_of"],
        "options": options, "recommended_option_id": best["option_id"], "comparison_option_id": ids["hold"],
        "flags": flags, "guarded": guarded, "reserve_pct": reserve_pct, "regime": regime, "phase": pulse["phase"],
        "limits": {"caps_after_rules": caps, "groups": groups, "max_group_share_pct": max_group_share,
                   "reserve_assets": list(reserve_assets)},
        "self_evolution_state": {"epoch": cfg["self_evolution_variables"]["epoch"], "max_reduce_fraction": fraction,
                                 "envelope": cfg["self_evolution_envelope"]["max_reduce_fraction"]},
    }
    proposal_sha = sha256_doc(bundle_body)
    bundle = {**bundle_body, "bundle_id": "bundle-" + proposal_sha[:16], "proposal_sha256": proposal_sha}
    validate_bundle(bundle, cfg)
    result = {
        "authority": PLAN_ONLY, "consensus": consensus, "engines": engines, "pulse": pulse,
        "capacity": {**cap_table, "caps_after_rules": caps, "momentum": momentum_notes, "group_share": group_notes},
        "reduce_ranking": ranking, "reduce_basket": basket,
        "pool": {"gross_rotation": gross_rotation, "gross_barbell": gross_barbell, "tranche_count": count, "times": times},
        "bundle": bundle,
    }
    if cfg["require_pre_step_delta"]:
        result["pre_step_gate"] = validate_execution_gate(
            cfg, bundle["bundle_id"], store=store, delta_record=inp.get("delta_record"),
            window_utc=inp.get("window_utc", inp["pulse"]["execution_cutoff"]), now_utc=inp["pulse"]["now"])
    return result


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
        self.deltas = HashChainLedger(self.dir / "deltas.jsonl")
        self.pulses = HashChainLedger(self.dir / "pulses.jsonl")

    # -- session pulse ratchet --------------------------------------------
    def session_state(self, session_id: str) -> Dict[str, Any]:
        """Tightest phase, reserve percentage and reserved amount checkpointed for this session (read-only)."""
        key = session_key(validate_session_id(session_id) or "")
        mine = [r for r in self._rows(self.pulses) if r.get("kind") == "pulse_checkpoint" and r.get("session_key") == key]
        if not mine:
            return {"session_key": key, "rows": 0, "phase": None, "reserve_pct": None, "reserved": None,
                    "policy_sha256": None}
        phase = max((str(r["phase"]) for r in mine), key=lambda p: PHASE_ORDER[p])
        return {"session_key": key, "rows": len(mine), "phase": phase,
                "reserve_pct": max(_d(r["reserve_pct"], "reserve_pct") for r in mine),
                "reserved": max(_d(r.get("reserved") or 0, "reserved") for r in mine),
                "policy_sha256": mine[0].get("policy_sha256")}

    def record_pulse(self, session_id: str, pulse: Mapping[str, Any], policy_sha256: str) -> Dict[str, Any]:
        """Checkpoint one evaluated pulse; an identical repeat returns the session's latest row."""
        sid = validate_session_id(session_id)
        if sid is None:
            raise DecisionError("SESSION_ID_REQUIRED")
        record = jsonable({"kind": "pulse_checkpoint", "authority": PLAN_ONLY, "session_id": sid,
                           "session_key": session_key(sid), "phase": pulse["phase"], "reserve_pct": pulse["reserve_pct"],
                           "reserved": (pulse.get("reserve") or {}).get("reserved", Decimal(0)),
                           "pre_window_alert": pulse.get("pre_window_alert", False),
                           "superseded_pre_window_alert": pulse.get("superseded_pre_window_alert", False),
                           "policy_sha256": policy_sha256})

        def existing(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            mine = [r for r in rows if r.get("kind") == "pulse_checkpoint" and r.get("session_key") == record["session_key"]]
            if mine and {k: v for k, v in _strip_chain(mine[-1]).items() if k != "seq"} == record:
                return mine[-1]
            return None

        self._rows(self.pulses)
        return self.pulses.append(lambda rows: {**record, "seq": len(rows) + 1}, existing=existing)

    def _rows(self, ledger: HashChainLedger) -> List[Dict[str, Any]]:
        rows = ledger.rows(strict=True)
        for row in rows:
            if row.get("kind") != "ledger_repair":
                require_plan_only(row, f"row {row.get('sha256', '')[:12]}")
        return rows

    def propose(self, bundle: Mapping[str, Any]) -> Dict[str, Any]:
        require_plan_only(bundle, "bundle")
        body = {k: v for k, v in bundle.items() if k not in ("bundle_id", "proposal_sha256")}
        digest = sha256_doc(body)
        if digest != bundle.get("proposal_sha256") or bundle.get("bundle_id") != "bundle-" + digest[:16]:
            raise DecisionError("PROPOSAL_CHANGED")
        record = {"kind": "strategy_proposal", "authority": PLAN_ONLY, "bundle_id": bundle["bundle_id"],
                  "revision": int(bundle["revision"]), "proposal_sha256": bundle["proposal_sha256"],
                  "as_of": bundle["as_of"], "recommended_option_id": bundle["recommended_option_id"],
                  "comparison_option_id": bundle["comparison_option_id"],
                  "options": [{"option_id": o["option_id"], "selectable": o["selectable"] is True,
                               "score": o["computed"]["score"],
                               "facets": o["facets"],
                               "blocked_reason": o.get("blocked_reason")} for o in bundle["options"]]}
        record = jsonable(record)

        def existing(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            return next((r for r in rows if _strip_chain(r) == record), None)

        self._rows(self.proposals)
        return self.proposals.append(record, existing=existing)

    def _latest_proposal(self, bundle_id: str) -> Dict[str, Any]:
        rows = [r for r in self._rows(self.proposals) if r.get("bundle_id") == bundle_id]
        if not rows:
            raise DecisionError("BUNDLE_UNKNOWN", bundle_id)
        return rows[-1]

    def record_pre_step_delta(self, delta: Mapping[str, Any]) -> Dict[str, Any]:
        """Append one observation for this exact proposal. A repeat of the latest is idempotent."""
        require_plan_only(delta, "delta")
        proposal = self._latest_proposal(str(delta.get("bundle_id", "")))
        if (delta.get("kind") != "pre_step_delta" or delta.get("revision") != proposal["revision"]
                or delta.get("proposal_sha256") != proposal["proposal_sha256"]):
            raise DecisionError("DELTA_LEDGER_MISMATCH")
        record = jsonable(delta)
        observed = _ts(record.get("observed_utc"), "observed_utc")
        record["window_utc"] = _utc(_ts(record.get("window_utc"), "window_utc"))

        def existing(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            latest, held_at_latest, pending = _delta_window(rows, proposal, record["window_utc"])
            if latest is not None:
                if _strip_chain(latest) == _apply_pending_stop(record, held_at_latest):
                    return latest
                last_time = _ts(latest["observed_utc"], "observed_utc")
                if observed < last_time or (observed == last_time and not record.get("hard_stop_reasons")):
                    raise DecisionError("DELTA_STALE")
            record.update(_apply_pending_stop(record, pending))
            return None

        self._rows(self.deltas)
        return self.deltas.append(record, existing=existing)

    def record_hard_stop_clearance(self, bundle_id: str, proposal_sha256: str, window_utc: Any,
                                   clearance_evidence: str, actor: str) -> Dict[str, Any]:
        """Clear this window's pending stop with evidence bound to its ledger digest."""
        _require_clearance(clearance_evidence, actor)
        proposal = self._latest_proposal(bundle_id)
        if proposal_sha256 != proposal["proposal_sha256"]:
            raise DecisionError("PROPOSAL_CHANGED")
        window = _utc(_ts(window_utc, "window_utc"))

        def record(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
            _, _, pending = _delta_window(rows, proposal, window)
            if pending is None:
                raise DecisionError("HARD_STOP_NOT_PENDING")
            return {"kind": "hard_stop_clearance", "authority": PLAN_ONLY, "bundle_id": bundle_id,
                    "proposal_sha256": proposal_sha256, "revision": proposal["revision"], "window_utc": window,
                    "stop_sha256": pending, "clearance_evidence": clearance_evidence, "actor": actor}

        self._rows(self.deltas)
        return self.deltas.append(record)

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
        return {name: ledger.verify(strict=True) for name, ledger in (
            ("proposals", self.proposals), ("decisions", self.decisions),
            ("pulses", self.pulses), ("deltas", self.deltas))}


def persistence_block(bundle: Mapping[str, Any], proposal_row: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Whether this plan's bundle is a persisted proposal (selectable through the ledger) or only a preview."""
    persisted = proposal_row is not None and proposal_row.get("proposal_sha256") == bundle["proposal_sha256"]
    return {"persisted": bool(persisted), "ledger": "proposals.jsonl" if persisted else None,
            "proposal_row_sha256": proposal_row["sha256"] if persisted else None,
            "bundle_id": bundle["bundle_id"], "proposal_sha256": bundle["proposal_sha256"],
            "mode": "persisted_proposal" if persisted else "preview_unpersisted"}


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
    parser.add_argument("command", choices=("score", "plan", "select", "resolve", "verify-ledger", "pulse", "render-html",
                                             "record-delta", "resolve-deadline"))
    parser.add_argument("--out-dir", type=Path, help="plan: write plan.json/receipt.json into a new directory")
    parser.add_argument("--out", type=Path, help="render-html: output HTML path")
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json")
        cfg = resolve_locked_config(args.config_json, args.input_json, args.manual_set, expected_kind=CONFIG_KIND,
                                    allow_new_top_keys=("selection", "resolution", "decision_input"))
        require_plan_only(cfg, "config")
        cmd = args.command
        # Every argument and identifier is checked before anything is written (ledger rows, out dirs).
        if args.out is not None and cmd != "render-html":
            raise DecisionError("OPTION_INVALID", "--out is only valid with render-html")
        if args.out_dir is not None and cmd != "plan":
            raise DecisionError("OPTION_INVALID", "--out-dir is only valid with plan")
        if cmd == "render-html" and args.out is None:
            raise DecisionError("OUT_REQUIRED", "--out")
        if args.out_dir is not None and args.out_dir.exists():
            raise DecisionError("OUT_DIR_EXISTS", args.out_dir.name)
        ledger_dir = (cfg.get("ledger") or {}).get("dir")
        ledger = DecisionLedger(ledger_dir) if ledger_dir else None
        if cmd in ("select", "resolve", "verify-ledger", "record-delta", "resolve-deadline") and ledger is None:
            raise DecisionError("LEDGER_DIR_REQUIRED", "--set ledger.dir=<path>")
        session_id: Optional[str] = None
        session_state: Optional[Dict[str, Any]] = None
        if cmd in ("plan", "render-html", "pulse"):
            pulse_in = (cfg.get("decision_input") or {}).get("pulse") or {}
            session_id = validate_session_id(pulse_in.get("session_id"))
            if ledger is not None and session_id is not None:
                session_state = ledger.session_state(session_id)
        policy_sha = sha256_doc(cfg.get("pulse") or {})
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
            pulse = evaluate_pulse(cfg["decision_input"]["pulse"], cfg["pulse"], session_state=session_state)
            if ledger is not None and session_id is not None:
                pulse["session"]["checkpoint_sha256"] = ledger.record_pulse(session_id, pulse, policy_sha)["sha256"]
            out = {"authority": PLAN_ONLY, "pulse": pulse}
        elif cmd in ("plan", "render-html"):
            gate = _gate_receipt(cfg)
            result = build_plan(cfg, session_state=session_state, store=ledger)
            result["pre_action_gate"] = gate
            proposal_row = ledger.propose(result["bundle"]) if ledger is not None else None
            if ledger is not None and session_id is not None:
                result["pulse"]["session"]["checkpoint_sha256"] = ledger.record_pulse(
                    session_id, result["pulse"], policy_sha)["sha256"]
            result["persistence"] = persistence_block(result["bundle"], proposal_row)
            receipt = build_receipt(cfg, result)
            if proposal_row is not None:
                receipt["proposal_row_sha256"] = proposal_row["sha256"]
            if cmd == "render-html":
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
        elif cmd in ("record-delta", "resolve-deadline"):
            inp = cfg["decision_input"]
            bundle_id = inp["bundle_id"]
            window = inp.get("window_utc", inp["pulse"]["execution_cutoff"])
            if cmd == "record-delta":
                delta = evaluate_pre_step_delta(cfg, ledger._latest_proposal(bundle_id), inp["proposed_deltas"],
                                                inp["hard_stop_reasons"], observed_utc=inp["observed_utc"],
                                                window_utc=window)
                out = {"authority": PLAN_ONLY, "row": ledger.record_pre_step_delta(delta)}
            else:
                out = resolve_choice_at_deadline(ledger, bundle_id, window, inp.get("delta_record"), cfg,
                                                 now_utc=inp["pulse"]["now"])
        elif cmd == "select":
            out = {"authority": PLAN_ONLY, "row": ledger.select(cfg.get("selection") or {},
                                                               max_note_chars=int(cfg["ledger"]["max_custom_note_chars"]))}
        elif cmd == "resolve":
            out = {"authority": PLAN_ONLY, "row": ledger.resolve(cfg.get("resolution") or {})}
        else:
            verdict = ledger.verify()
            out = {"authority": PLAN_ONLY, "ok": all(v["ok"] for v in verdict.values()), **verdict}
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
