# SPDX-License-Identifier: Apache-2.0
"""Closed-loop, bounded self-evolution calibrator for decision CMD parameters.

The calibrator never edits a configuration file.  It validates the installed *envelope*
(min / max / step for tunable variables, lower / upper bounds for source weights), turns
realized outcomes into counterfactual feedback against the hold option, and emits a
``self_evolution_proposal`` document (optionally appended to a hash-chained ledger) that an
operator may apply by editing the config through the normal ``config-json`` layer.

Rules
-----
* Envelope: ``min``/``max``/``step`` must equal the installed envelope (``ENVELOPE_WIDENED``);
  ``0 < min <= value <= max < 1`` (``FRACTION_INVALID``); ``(value - min) % step == 0`` in
  Decimal (``FRACTION_OFF_GRID``).  Weight bounds are locked by the config layer, values must lie
  inside them (``WEIGHT_OUT_OF_BOUNDS``) and sum exactly to ``sum_must_equal``
  (``WEIGHTS_SUM_INVALID``).
* Feedback (``counterfactual_alpha``): ``w = clamp(turnover/100, 0, 1)``;
  reduce ``alpha = w * (0 - mean(reduce))``; allocate ``alpha = w * mean(allocate)``;
  rotation ``alpha = w * (mean(allocate) - mean(reduce))``; barbell
  ``alpha = w * (risk*(1-r) + buffer*r - mean(reduce))``; hold ``alpha = 0``.  A record is
  ``pending`` when its evaluation day is not after the decision day, the benchmark is missing, or
  any target return is missing.  Records deduplicate on ``(bundle_id, choice_sha256)``.
* Update (derived; the reference declared variables but shipped no updater): at most one step
  per epoch, only with ``min_measured_records`` measured records in the current epoch.  The
  fraction moves one ``step`` up when mean alpha ``> epsilon`` and reconciliation is healthy, one
  step down when mean alpha ``< -epsilon`` or reconciliation failed.  Source weights move
  ``weight_step_pct`` from a strictly worse to the best observed source inside bounds, keeping
  the sum: never on equal performance, never to a lower tier when the best is at its upper bound.
  Sources without observations are reported as ``bootstrapped`` and never moved.
* Measurement: an absent, empty (``[]``) or ``null``-holding return sample is *unmeasured*
  (``pending``); only ``hold`` measures ``alpha = 0`` without returns.
* Rollback: keep the prior epoch; revert when the mean alpha of the next ``rollback_window``
  measured records falls below the baseline that justified the change, or a validator refuses.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config
from .hash_chain_ledger import HashChainLedger, LedgerError
from .tranche_binpack import TrancheError, dec

CONFIG_KIND = "pwos-decision-cmd-config"
PLAN_ONLY = "plan_only"


class CalibrationError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _dec(value: Any, field: str) -> Decimal:
    try:
        return dec(value, field)
    except TrancheError as exc:
        raise CalibrationError("FRACTION_INVALID" if "fraction" in field else "NUMBER_INVALID", field) from exc


# ---------------------------------------------------------------------------
# Envelope validation
# ---------------------------------------------------------------------------

def validate_fraction_envelope(variable: Mapping[str, Any], installed: Mapping[str, Any],
                               name: str = "max_reduce_fraction") -> Decimal:
    """Validate one bounded fraction variable against its installed envelope; returns the value."""
    for key in ("min", "max", "step"):
        if key not in variable or _dec(variable[key], f"{name}.{key}") != _dec(installed[key], f"installed.{key}"):
            raise CalibrationError("ENVELOPE_WIDENED", f"{name}.{key}")
    value = _dec(variable.get("value"), f"{name}.fraction")
    lo, hi, step = (_dec(installed[k], k) for k in ("min", "max", "step"))
    if not (Decimal(0) < lo <= value <= hi < Decimal(1)) or step <= 0:
        raise CalibrationError("FRACTION_INVALID", f"{name}={value}")
    if (value - lo) % step != 0:
        raise CalibrationError("FRACTION_OFF_GRID", f"{name}={value} step={step}")
    return value


def validate_source_weights(weights: Mapping[str, Any], bounds: Mapping[str, Sequence[Any]], *,
                            sum_must_equal: Any, no_inference_time_reweighting: Any = True,
                            required_sources: Optional[Iterable[str]] = None) -> Dict[str, Decimal]:
    """Fail-closed source weight validation shared by the engine and the calibrator."""
    if no_inference_time_reweighting is not True:
        raise CalibrationError("REWEIGHT_FLAG_REQUIRED", "no_inference_time_reweighting must be true")
    required = set(required_sources) if required_sources is not None else set(bounds)
    if set(weights) != set(bounds) or set(bounds) != required:
        raise CalibrationError("WEIGHT_KEYS_MISMATCH", ",".join(sorted(set(weights) ^ set(bounds) | (set(bounds) ^ required))))
    out: Dict[str, Decimal] = {}
    for source in sorted(bounds):
        pair = bounds[source]
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise CalibrationError("WEIGHT_BOUNDS_INVALID", source)
        lo, hi = _dec(pair[0], f"{source}.lo"), _dec(pair[1], f"{source}.hi")
        w = _dec(weights[source], f"{source}.weight")
        if not (Decimal(0) <= lo <= w <= hi <= Decimal(100)):
            raise CalibrationError("WEIGHT_OUT_OF_BOUNDS", f"{source}={w} not in [{lo},{hi}]")
        out[source] = w
    if sum(out.values(), Decimal(0)) != _dec(sum_must_equal, "sum_must_equal"):
        raise CalibrationError("WEIGHTS_SUM_INVALID", str(sum(out.values(), Decimal(0))))
    return out


# ---------------------------------------------------------------------------
# Feedback
# ---------------------------------------------------------------------------

def _mean(values: Optional[Sequence[Any]], field: str) -> Optional[Decimal]:
    """Mean of a return sample, or ``None`` (unmeasured) when the sample is absent, empty or has a ``null``.

    An empty list is *no observation*, exactly like ``null``: treating it as ``0`` would count an
    unobserved decision as a measured zero return and let it fill the evidence threshold.
    """
    if values is None:
        return None
    if not isinstance(values, (list, tuple)):
        raise CalibrationError("NUMBER_INVALID", field)
    if not values or any(v is None for v in values):
        return None
    nums = [_dec(v, field) for v in values]
    return sum(nums, Decimal(0)) / len(nums)


def counterfactual_alpha(record: Mapping[str, Any]) -> Dict[str, Any]:
    """Alpha of one decision against the hold option, measured at the next evaluation."""
    kind = str(record.get("option_kind", ""))
    key = {"bundle_id": record.get("bundle_id"), "choice_sha256": record.get("choice_sha256"), "epoch": record.get("epoch")}
    if str(record.get("eval_day", "")) <= str(record.get("day", "")) or not record.get("benchmark_present", False):
        return {**key, "status": "pending_next_evaluation", "alpha": None}
    w = min(max(_dec(record.get("turnover_pct", 0), "turnover_pct") / 100, Decimal(0)), Decimal(1))
    reduce = _mean(record.get("reduce_returns_pct"), "reduce_returns_pct")
    alloc = _mean(record.get("allocate_returns_pct"), "allocate_returns_pct")
    if kind == "hold":
        alpha: Optional[Decimal] = Decimal(0)
    elif kind == "reduce":
        alpha = None if reduce is None else w * (Decimal(0) - reduce)
    elif kind == "allocate":
        alpha = None if alloc is None else w * alloc
    elif kind == "rotation":
        alpha = None if reduce is None or alloc is None else w * (alloc - reduce)
    elif kind == "barbell":
        risk, buf = record.get("risk_return_pct"), record.get("buffer_return_pct")
        if reduce is None or risk is None or buf is None:
            alpha = None
        else:
            r = _dec(record.get("reserve_pct", 0), "reserve_pct") / 100
            alpha = w * (_dec(risk, "risk_return_pct") * (1 - r) + _dec(buf, "buffer_return_pct") * r - reduce)
    else:
        raise CalibrationError("OPTION_KIND_INVALID", kind)
    if alpha is None:
        return {**key, "status": "pending_next_evaluation", "alpha": None}
    return {**key, "status": "measured", "alpha": alpha}


def summarize_feedback(records: Iterable[Mapping[str, Any]], *, epoch: Optional[str] = None) -> Dict[str, Any]:
    seen: set[tuple] = set()
    measured: List[Decimal] = []
    pending = 0
    duplicates = 0
    for rec in records:
        ident = (rec.get("bundle_id"), rec.get("choice_sha256"))
        if ident in seen:
            duplicates += 1
            continue
        seen.add(ident)
        if epoch is not None and rec.get("epoch") != epoch:
            continue
        res = counterfactual_alpha(rec)
        if res["status"] == "measured":
            measured.append(res["alpha"])
        else:
            pending += 1
    avg = sum(measured, Decimal(0)) / len(measured) if measured else None
    wins = sum(1 for a in measured if a > 0)
    return {"measured_count": len(measured), "pending_count": pending, "duplicate_count": duplicates,
            "mean_alpha": avg, "cumulative_alpha": sum(measured, Decimal(0)),
            "win_rate": (Decimal(wins) / len(measured)) if measured else None}


# ---------------------------------------------------------------------------
# Update proposal and rollback
# ---------------------------------------------------------------------------

def next_epoch(epoch: str) -> str:
    match = re.fullmatch(r"(.*?)(\d+)", epoch)
    if not match:
        return f"{epoch}-1"
    head, num = match.groups()
    return f"{head}{int(num) + 1:0{len(num)}d}"


def _move_weights(weights: Dict[str, Decimal], bounds: Mapping[str, Sequence[Any]],
                  skill: Mapping[str, Mapping[str, Any]], step: Decimal) -> Dict[str, Any]:
    """Move ``step`` points from a strictly worse observed source to the best observed source.

    The performance metric is ``(brier, -hit_rate)`` (lower is better) and is kept apart from the
    name used only to order ties deterministically.  Receivers are restricted to the top performance
    tier: when every top-tier source is at its upper bound nothing moves (falling back to a lower
    tier would shift weight away from a better source).  A donor must perform strictly worse than the
    receiver, so equal performance never moves weight; donors are tried worst first and a donor at
    its lower bound yields to the next strictly worse one.
    """
    observed = sorted(s for s in weights if int((skill.get(s) or {}).get("n", 0)) > 0)
    bootstrapped = sorted(s for s in weights if s not in observed)

    def performance(source: str) -> tuple:
        row = skill[source]
        return (_dec(row.get("brier", 1), f"{source}.brier"), -_dec(row.get("hit_rate", 0), f"{source}.hit_rate"))

    perf = {s: performance(s) for s in observed}
    unmoved = {"weights": dict(weights), "moved": None, "bootstrapped": bootstrapped}
    if not perf:
        return {**unmoved, "reason": "NO_OBSERVED_SOURCES"}
    best_perf = min(perf.values())
    receivers = sorted(s for s in observed if perf[s] == best_perf)
    donors = sorted((s for s in observed if perf[s] > best_perf), key=lambda s: (perf[s], s), reverse=True)
    if not donors:
        return {**unmoved, "reason": "NO_STRICTLY_WORSE_DONOR"}
    for receiver in receivers:
        if weights[receiver] + step > _dec(bounds[receiver][1], "hi"):
            continue
        for donor in donors:
            if weights[donor] - step >= _dec(bounds[donor][0], "lo"):
                new = dict(weights)
                new[donor] -= step
                new[receiver] += step
                return {"weights": new, "moved": {"from": donor, "to": receiver, "points": step},
                        "bootstrapped": bootstrapped, "reason": "MOVED_TO_STRICTLY_BETTER"}
        return {**unmoved, "reason": "DONORS_AT_LOWER_BOUND"}
    return {**unmoved, "reason": "BEST_AT_UPPER_BOUND"}


def propose_update(cfg: Mapping[str, Any], calibration_input: Mapping[str, Any],
                   *, prior_rows: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    """Return a ``self_evolution_proposal`` document; never mutates ``cfg``."""
    if cfg.get("authority") != PLAN_ONLY:
        raise CalibrationError("AUTHORITY_PLAN_ONLY_REQUIRED", "config")
    envelope = cfg["self_evolution_envelope"]["max_reduce_fraction"]
    variables = cfg["self_evolution_variables"]
    consensus = cfg["consensus"]
    rules = cfg["calibration"]
    fraction = validate_fraction_envelope(variables["max_reduce_fraction"], envelope)
    bounds = cfg["source_weight_bounds"]
    weights = validate_source_weights(consensus["weights_pct"], bounds, sum_must_equal=consensus["sum_must_equal"],
                                      no_inference_time_reweighting=consensus.get("no_inference_time_reweighting"))
    epoch = str(variables["epoch"])
    summary = summarize_feedback(calibration_input.get("feedback_records") or [], epoch=epoch)
    base = {"kind": "self_evolution_proposal", "authority": PLAN_ONLY, "epoch_from": epoch,
            "evidence": summary, "current": {"max_reduce_fraction": fraction, "weights_pct": weights}}
    if any(r.get("epoch_from") == epoch and r.get("changed") for r in prior_rows):
        return {**base, "changed": False, "reason": "ALREADY_UPDATED_THIS_EPOCH", "epoch_to": epoch}
    needed = int(rules["min_measured_records"])
    skill = calibration_input.get("source_skill") or {}
    bootstrapped = sorted(s for s in weights if int((skill.get(s) or {}).get("n", 0)) <= 0)
    if summary["measured_count"] < needed:
        return {**base, "changed": False, "reason": "INSUFFICIENT_EVIDENCE", "required": needed,
                "epoch_to": epoch, "bootstrapped_sources": bootstrapped}
    eps = _dec(rules["alpha_epsilon"], "alpha_epsilon")
    tau = _dec(rules["max_reconciliation_error_rate"], "max_reconciliation_error_rate")
    recon = calibration_input.get("reconciliation") or {}
    recon_failed = bool(recon.get("failed", False))
    recon_rate = _dec(recon.get("error_rate", 0), "error_rate")
    step = _dec(envelope["step"], "step")
    mean_alpha = summary["mean_alpha"]
    delta = Decimal(0)
    if recon_failed or mean_alpha < -eps:
        delta = -step
    elif mean_alpha > eps and recon_rate <= tau:
        delta = step
    proposed_fraction = min(max(fraction + delta, _dec(envelope["min"], "min")), _dec(envelope["max"], "max"))
    moved = _move_weights(weights, bounds, skill, _dec(rules["weight_step_pct"], "weight_step_pct"))
    proposed_vars = {**variables, "max_reduce_fraction": {**variables["max_reduce_fraction"], "value": proposed_fraction}}
    validate_fraction_envelope(proposed_vars["max_reduce_fraction"], envelope)
    validate_source_weights(moved["weights"], bounds, sum_must_equal=consensus["sum_must_equal"])
    changed = proposed_fraction != fraction or moved["moved"] is not None
    new_epoch = next_epoch(epoch) if changed else epoch
    proposed_vars["epoch"] = new_epoch
    return {
        **base,
        "changed": changed,
        "reason": "EVIDENCE_THRESHOLD_MET" if changed else "WITHIN_EPSILON",
        "epoch_to": new_epoch,
        "proposed": {"self_evolution_variables": proposed_vars, "weights_pct": moved["weights"]},
        "changes": {"max_reduce_fraction_delta": proposed_fraction - fraction, "weight_move": moved["moved"],
                    "weight_move_reason": moved["reason"]},
        "bootstrapped_sources": moved["bootstrapped"],
        "rollback": {"prior_epoch": epoch, "prior_variables": dict(variables), "prior_weights_pct": weights,
                     "baseline_alpha": mean_alpha, "window": int(rules["rollback_window"]),
                     "revert_if": "mean alpha of the next window is below baseline_alpha or a validator refuses"},
    }


def evaluate_rollback(baseline_alpha: Any, post_change_alphas: Sequence[Any], *, window: int,
                      validator_ok: bool = True) -> Dict[str, Any]:
    if not validator_ok:
        return {"decision": "revert", "reason": "VALIDATOR_REFUSED"}
    if len(post_change_alphas) < int(window):
        return {"decision": "pending", "reason": "WINDOW_INCOMPLETE", "observed": len(post_change_alphas)}
    sample = [_dec(a, "alpha") for a in post_change_alphas[: int(window)]]
    mean_after = sum(sample, Decimal(0)) / len(sample)
    if mean_after < _dec(baseline_alpha, "baseline_alpha"):
        return {"decision": "revert", "reason": "BELOW_BASELINE", "mean_after": mean_after}
    return {"decision": "keep", "reason": "AT_OR_ABOVE_BASELINE", "mean_after": mean_after}


def jsonable(obj: Any) -> Any:
    """Decimal-safe JSON projection (Decimals become canonical strings)."""
    if isinstance(obj, Decimal):
        return format(obj, "f")
    if isinstance(obj, Mapping):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    return obj


def append_proposal(ledger_path: Path | str, proposal: Mapping[str, Any]) -> Dict[str, Any]:
    """Append a proposal to a hash-chained ledger; identical repeats return the existing row."""
    ledger = HashChainLedger(ledger_path)
    doc = jsonable(proposal)

    def existing(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        for row in rows:
            if {k: v for k, v in row.items() if k not in ("utc", "prev_sha256", "sha256")} == doc:
                return row
        return None

    return ledger.append(doc, existing=existing)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos self-evolution-calibrator", description=__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    parser.add_argument("command", choices=("validate", "propose", "rollback-check"))
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json")
        cfg = resolve_locked_config(args.config_json, args.input_json, args.manual_set, expected_kind=CONFIG_KIND,
                                    allow_new_top_keys=("calibration_input",))
        if cfg.get("authority") != PLAN_ONLY:
            raise CalibrationError("AUTHORITY_PLAN_ONLY_REQUIRED", "config")
        cal_in = cfg.get("calibration_input") or {}
        ledger_dir = (cfg.get("ledger") or {}).get("dir")
        ledger_path = Path(ledger_dir) / "calibration.jsonl" if ledger_dir else None
        if args.command == "validate":
            result: Dict[str, Any] = {
                "ok": True,
                "max_reduce_fraction": validate_fraction_envelope(cfg["self_evolution_variables"]["max_reduce_fraction"],
                                                                  cfg["self_evolution_envelope"]["max_reduce_fraction"]),
                "weights_pct": validate_source_weights(cfg["consensus"]["weights_pct"], cfg["source_weight_bounds"],
                                                       sum_must_equal=cfg["consensus"]["sum_must_equal"],
                                                       no_inference_time_reweighting=cfg["consensus"].get("no_inference_time_reweighting")),
            }
        elif args.command == "propose":
            prior = HashChainLedger(ledger_path).rows() if ledger_path else []
            result = propose_update(cfg, cal_in, prior_rows=prior)
            if ledger_path and result.get("changed"):
                result["ledger_row_sha256"] = append_proposal(ledger_path, result)["sha256"]
        else:
            rb = cal_in.get("rollback") or {}
            result = evaluate_rollback(rb.get("baseline_alpha", 0), rb.get("post_change_alphas", []),
                                       window=int(cfg["calibration"]["rollback_window"]),
                                       validator_ok=bool(rb.get("validator_ok", True)))
        result["config_sha256"] = cfg["_config_provenance"]["effective_sha256"]
        print(json.dumps(jsonable(result), ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (ConfigRefusal, CalibrationError, LedgerError) as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
