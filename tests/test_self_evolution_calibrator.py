# SPDX-License-Identifier: Apache-2.0
"""Bounded self-evolution calibrator: envelope, counterfactual feedback, update and rollback."""
from __future__ import annotations

import json
import subprocess
import sys
from decimal import Decimal as D
from pathlib import Path

import pytest

from patchwork_os import self_evolution_calibrator as cal
from patchwork_os.config_loader import resolve_locked_config
from patchwork_os.hash_chain_ledger import HashChainLedger

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / "config" / "decision_cmd.example.json"
ENVELOPE = {"min": 0.10, "max": 0.75, "step": 0.05}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _cfg():
    return resolve_locked_config(CONFIG, None, None, expected_kind=cal.CONFIG_KIND, allow_new_top_keys=("calibration_input",))


def _record(i, alpha_sign=1, epoch="epoch-0001", **kw):
    base = {"bundle_id": f"bundle-{i}", "choice_sha256": f"{i:064x}", "epoch": epoch, "option_kind": "reduce",
            "turnover_pct": 10, "reduce_returns_pct": [-1 * alpha_sign], "day": "2026-01-10", "eval_day": "2026-01-11",
            "benchmark_present": True}
    return {**base, **kw}


def test_fraction_envelope_grid_and_widening() -> None:
    assert cal.validate_fraction_envelope({**ENVELOPE, "value": 0.55}, ENVELOPE) == D("0.55")
    with pytest.raises(cal.CalibrationError) as exc:
        cal.validate_fraction_envelope({**ENVELOPE, "value": 0.57}, ENVELOPE)
    assert exc.value.code == "FRACTION_OFF_GRID"
    with pytest.raises(cal.CalibrationError) as exc:
        cal.validate_fraction_envelope({**ENVELOPE, "max": 0.8, "value": 0.55}, ENVELOPE)
    assert exc.value.code == "ENVELOPE_WIDENED"
    for bad in (True, float("nan"), 0, 0.8):
        with pytest.raises(cal.CalibrationError):
            cal.validate_fraction_envelope({**ENVELOPE, "value": bad}, ENVELOPE)


def test_counterfactual_alpha_formulas_pending_and_dedupe() -> None:
    reduce = cal.counterfactual_alpha({"option_kind": "reduce", "turnover_pct": 12, "reduce_returns_pct": [-2],
                                       "day": "2026-01-10", "eval_day": "2026-01-11", "benchmark_present": True})
    assert reduce["status"] == "measured" and reduce["alpha"] == D("0.24")
    rotation = cal.counterfactual_alpha({"option_kind": "rotation", "turnover_pct": 50, "reduce_returns_pct": [1, 3],
                                         "allocate_returns_pct": [4], "day": "d1", "eval_day": "d2", "benchmark_present": True})
    assert rotation["alpha"] == D("1.0")
    barbell = cal.counterfactual_alpha({"option_kind": "barbell", "turnover_pct": 100, "reduce_returns_pct": [1],
                                        "risk_return_pct": 4, "buffer_return_pct": 0, "reserve_pct": 50,
                                        "day": "d1", "eval_day": "d2", "benchmark_present": True})
    assert barbell["alpha"] == D("1.0")
    missing = cal.counterfactual_alpha({"option_kind": "reduce", "turnover_pct": 12, "reduce_returns_pct": [None],
                                        "day": "d1", "eval_day": "d2", "benchmark_present": True})
    assert missing["status"] == "pending_next_evaluation" and missing["alpha"] is None
    same_day = cal.counterfactual_alpha({"option_kind": "reduce", "turnover_pct": 12, "reduce_returns_pct": [-2],
                                         "day": "d2", "eval_day": "d2", "benchmark_present": True})
    assert same_day["status"] == "pending_next_evaluation"
    summary = cal.summarize_feedback([_record(1), _record(1), _record(2, alpha_sign=-1)])
    assert summary["duplicate_count"] == 1 and summary["measured_count"] == 2 and summary["win_rate"] == D("0.5")


def test_update_requires_evidence_moves_one_step_and_marks_bootstrapped(tmp_path: Path) -> None:
    cfg = _cfg()
    few = cal.propose_update(cfg, {"feedback_records": [_record(i) for i in range(3)]})
    assert few["changed"] is False and few["reason"] == "INSUFFICIENT_EVIDENCE"
    skill = {"SOURCE_1": {"n": 20, "brier": 0.30, "hit_rate": 0.5}, "SOURCE_2": {"n": 20, "brier": 0.10, "hit_rate": 0.7},
             "SOURCE_5": {"n": 20, "brier": 0.20, "hit_rate": 0.6}}
    good = cal.propose_update(cfg, {"feedback_records": [_record(i) for i in range(12)], "source_skill": skill,
                                    "reconciliation": {"failed": False, "error_rate": 0}})
    assert good["changed"] is True and good["epoch_to"] == "epoch-0002"
    assert good["proposed"]["self_evolution_variables"]["max_reduce_fraction"]["value"] == D("0.55")
    assert good["changes"]["weight_move"] == {"from": "SOURCE_1", "to": "SOURCE_2", "points": D(1)}
    assert sum(good["proposed"]["weights_pct"].values()) == D(100)
    assert good["bootstrapped_sources"] == ["SOURCE_3", "SOURCE_4"]
    assert good["authority"] == "plan_only" and cfg["self_evolution_variables"]["max_reduce_fraction"]["value"] == 0.50

    failed = cal.propose_update(cfg, {"feedback_records": [_record(i) for i in range(12)],
                                      "reconciliation": {"failed": True}})
    assert failed["proposed"]["self_evolution_variables"]["max_reduce_fraction"]["value"] == D("0.45")

    ledger_path = tmp_path / "calibration.jsonl"
    row = cal.append_proposal(ledger_path, good)
    assert cal.append_proposal(ledger_path, good)["sha256"] == row["sha256"]
    assert HashChainLedger(ledger_path).verify()["rows"] == 1
    again = cal.propose_update(cfg, {"feedback_records": [_record(i) for i in range(12)]},
                               prior_rows=HashChainLedger(ledger_path).rows())
    assert again["changed"] is False and again["reason"] == "ALREADY_UPDATED_THIS_EPOCH"


def test_rollback_rule() -> None:
    assert cal.evaluate_rollback("0.2", ["0.1"] * 5, window=5)["decision"] == "revert"
    assert cal.evaluate_rollback("0.2", ["0.3"] * 5, window=5)["decision"] == "keep"
    assert cal.evaluate_rollback("0.2", ["0.3"] * 2, window=5)["decision"] == "pending"
    assert cal.evaluate_rollback("0.2", [], window=5, validator_ok=False)["decision"] == "revert"


def _cli(*args):
    src = str(REPO_ROOT / "src")
    return subprocess.run([sys.executable, "-X", "utf8", "-B", "-c",
                           f"import sys; sys.path.insert(0, {src!r}); from patchwork_os.self_evolution_calibrator import main; "
                           "raise SystemExit(main(sys.argv[1:]))", *args],
                          capture_output=True, shell=False, creationflags=NO_WINDOW)


def test_calibrator_cli_validate_propose_and_locked_refusal() -> None:
    run = _cli("--config-json", str(CONFIG), "validate")
    assert run.returncode == 0, run.stderr.decode("utf-8")
    assert json.loads(run.stdout.decode("utf-8"))["max_reduce_fraction"] == "0.5"
    run = _cli("--config-json", str(CONFIG), "propose")
    assert run.returncode == 0 and json.loads(run.stdout.decode("utf-8"))["reason"] == "INSUFFICIENT_EVIDENCE"
    run = _cli("--config-json", str(CONFIG), "--set", "self_evolution_envelope.max_reduce_fraction.max=0.9", "validate")
    assert run.returncode == 2 and b"LOCKED_KEY_OVERRIDE_REFUSED" in run.stderr
