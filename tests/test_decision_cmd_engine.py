# SPDX-License-Identifier: Apache-2.0
"""Decision CMD engine: consensus, strategy radar, pulse ratchet, ledger and CLI round trip."""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
from decimal import Decimal as D
from pathlib import Path

import pytest

from patchwork_os import decision_cmd_engine as eng
from patchwork_os.config_loader import ConfigRefusal, resolve_locked_config

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / "config" / "decision_cmd.example.json"
SOURCES = ["SOURCE_1", "SOURCE_2", "SOURCE_3", "SOURCE_4", "SOURCE_5"]
WEIGHTS = {"SOURCE_1": D(40), "SOURCE_2": D(20), "SOURCE_3": D(10), "SOURCE_4": D(5), "SOURCE_5": D(25)}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _votes(asset, values, sources=SOURCES, as_of="2026-01-14"):
    out = []
    for src, val in zip(sources, values):
        vote = {"asset": asset, "source": src, "as_of": as_of, "value_pct": val}
        vote["evidence_sha256"] = eng.vote_evidence_sha256(vote)
        out.append(vote)
    return out


def _score(votes, weights=WEIGHTS, **kw):
    return eng.score_consensus(votes, weights, as_of="2026-01-15", max_source_age_days=7,
                               value_range_pct=[-100, 10000], source_clamps_pct=kw.get("clamps", {}),
                               universe=["ASSET_A"])["ASSET_A"]


def _cfg(**sets):
    return resolve_locked_config(CONFIG, None, [f"{k}={v}" for k, v in sets.items()], expected_kind=eng.CONFIG_KIND,
                                 allow_new_top_keys=("selection", "resolution", "decision_input"))


def _cli(*args, cwd=REPO_ROOT):
    env_src = str(REPO_ROOT / "src")
    return subprocess.run([sys.executable, "-X", "utf8", "-B", "-c",
                           f"import sys; sys.path.insert(0, {env_src!r}); from patchwork_os.decision_cmd_engine import main; "
                           "raise SystemExit(main(sys.argv[1:]))", *args],
                          capture_output=True, cwd=str(cwd), shell=False, creationflags=NO_WINDOW)


def test_consensus_weighted_score_and_no_silent_reweight() -> None:
    assert _score(_votes("ASSET_A", [0, 10, 20, 30, 40]))["score"] == D("15.5")
    alt = {**WEIGHTS, "SOURCE_1": D(30), "SOURCE_2": D(30)}
    assert _score(_votes("ASSET_A", [0, 10, 20, 30, 40]), weights=alt)["score"] == D("16.5")
    missing = _score(_votes("ASSET_A", [0, 10, 20, 30], sources=SOURCES[:4]))
    assert missing["score"] is None and missing["missing"] == ["SOURCE_5"]
    assert missing["confidence"] == "incomplete_no_reweight" and missing["order_eligible"] is False
    stale = _score(_votes("ASSET_A", [0, 10, 20, 30]) + _votes("ASSET_A", [40], sources=["SOURCE_5"], as_of="2025-12-01"))
    assert stale["score"] is None and stale["exclusions"][0]["reason"] == "STALE_SOURCE"
    clamped = _score(_votes("ASSET_A", [0, 0, 0, 0, 400]), clamps={"SOURCE_5": [-50, 150]})
    assert clamped["score"] == D("37.5")


def test_consensus_evidence_refusals() -> None:
    votes = _votes("ASSET_A", [0, 10, 20, 30, 40])
    tampered = copy.deepcopy(votes)
    tampered[0]["value_pct"] = 99
    with pytest.raises(eng.DecisionError) as exc:
        _score(tampered)
    assert exc.value.code == "EVIDENCE_HASH_MISMATCH"
    with pytest.raises(eng.DecisionError) as exc:
        _score(votes + [votes[0]])
    assert exc.value.code == "DUPLICATE_VOTE"
    with pytest.raises(eng.DecisionError) as exc:
        _score(votes[:4] + [{**votes[0], "asset": "ASSET_A", "source": "SOURCE_5"}])
    assert exc.value.code in {"EVIDENCE_HASH_MISMATCH", "REUSED_EVIDENCE"}
    with pytest.raises(eng.DecisionError) as exc:
        _score(_votes("ASSET_A", [0, 10, 20, 30, 20000]))
    assert exc.value.code == "VALUE_OUT_OF_RANGE"
    with pytest.raises(eng.DecisionError) as exc:
        _score(_votes("ASSET_A", [1], sources=["SOURCE_9"]))
    assert exc.value.code == "UNMAPPED_VOTE"


def test_weight_envelope_refusals_through_plan() -> None:
    with pytest.raises(eng.DecisionError) as exc:
        eng.build_plan(_cfg(**{"consensus.weights_pct.SOURCE_1": 29}))
    assert exc.value.code == "WEIGHTS_SUM_INVALID"
    with pytest.raises(eng.DecisionError) as exc:
        eng.build_plan(_cfg(**{"consensus.weights_pct.SOURCE_1": 5, "consensus.weights_pct.SOURCE_2": 55}))
    assert exc.value.code == "WEIGHT_OUT_OF_BOUNDS"
    with pytest.raises(eng.DecisionError) as exc:
        eng.build_plan(_cfg(**{"self_evolution_variables.max_reduce_fraction.value": 0.57}))
    assert exc.value.code == "FRACTION_OFF_GRID"


@pytest.mark.parametrize("values,expected", [
    ([62, 66, 78, 58, 100], ("69.8", "C", 3)),
    ([80, 72, 92, 74, 86], ("79.3", "B", 4)),
    ([85, 95, 91, 94, 92], ("91.8", "S", 5)),
    ([35, 58, 25, 30, 74], ("44.2", "D", 1)),
])
def test_strategy_radar_score_tier_strength(values, expected) -> None:
    cfg = _cfg()
    weights = [D(str(a["weight"])) for a in cfg["radar_axes"]]
    got = eng.score_facets([D(v) for v in values], weights, cfg)
    assert (str(got["score"]), got["tier"], got["strength"]) == expected


def test_full_plan_bundle_contract_and_validator_recompute() -> None:
    cfg = _cfg()
    result = eng.build_plan(cfg)
    bundle = result["bundle"]
    ids = [o["option_id"] for o in bundle["options"]]
    assert ids == ["S1_HOLD", "S2_INDEPENDENT_REDUCE", "S3_INDEPENDENT_ALLOCATE",
                   "S4_SYN_SELF_FUNDED_ROTATION", "S5_SYN_GATED_BARBELL"]
    assert bundle["authority"] == "plan_only" and bundle["recommended_option_id"] == "S5_SYN_GATED_BARBELL"
    opts = {o["option_id"]: o for o in bundle["options"]}
    assert opts["S3_INDEPENDENT_ALLOCATE"]["blocked_reason"] == "STRATEGY_FUNDING_INSUFFICIENT"
    assert opts["S3_INDEPENDENT_ALLOCATE"]["computed"]["score"] == 0
    assert any(n.startswith("EXPANSION_PENALTY") for n in opts["S4_SYN_SELF_FUNDED_ROTATION"]["adjustments"])
    assert result["consensus"]["ASSET_C"]["score"] is None
    assert result["pulse"]["reserve_pct"] == D(50) and result["pulse"]["triggered_guards"] == ["ASSET_C"]
    barbell = opts["S5_SYN_GATED_BARBELL"]["plan"]
    for t in barbell["tranches"]:
        assert not set(t["reduce_assets"]) & set(t["allocate_assets"])
    assert "BUFFER_UNIT" in barbell["target_allocates"]
    assert eng.validate_bundle(bundle, cfg)["ok"] is True

    tampered = copy.deepcopy(bundle)
    tampered["options"][0]["computed"]["score"] = D(100)
    with pytest.raises(eng.DecisionError) as exc:
        eng.validate_bundle(tampered, cfg)
    assert exc.value.code == "STRATEGY_COMPUTED_MISMATCH"
    four = copy.deepcopy(bundle)
    four["options"] = four["options"][:4]
    with pytest.raises(eng.DecisionError) as exc:
        eng.validate_bundle(four, cfg)
    assert exc.value.code == "STRATEGY_COUNT_INVALID"
    bad_parent = copy.deepcopy(bundle)
    bad_parent["options"][4]["parents"] = ["S4_SYN_SELF_FUNDED_ROTATION", "S1_HOLD"]
    with pytest.raises(eng.DecisionError) as exc:
        eng.validate_bundle(bad_parent, cfg)
    assert exc.value.code == "STRATEGY_SYNERGY_PARENTS_INVALID"
    live = copy.deepcopy(bundle)
    live["authority"] = "live"
    with pytest.raises(eng.DecisionError) as exc:
        eng.validate_bundle(live, cfg)
    assert exc.value.code == "AUTHORITY_PLAN_ONLY_REQUIRED"


def test_hold_first_and_risk_expansion_gating() -> None:
    cfg = _cfg(**{"decision_input.pulse.regime_inputs": "null"})
    bundle = eng.build_plan(cfg)["bundle"]
    opts = {o["option_id"]: o for o in bundle["options"]}
    assert bundle["regime"] == "UNKNOWN" and bundle["flags"]["hold_first"] is True
    assert bundle["recommended_option_id"] == "S1_HOLD"
    assert opts["S4_SYN_SELF_FUNDED_ROTATION"]["blocked_reason"].startswith("RISK_EXPANSION_BLOCKED")
    assert opts["S5_SYN_GATED_BARBELL"]["selectable"] is True


def test_locked_keys_refuse_input_and_set_overrides(tmp_path: Path) -> None:
    with pytest.raises(ConfigRefusal) as exc:
        _cfg(authority="live")
    assert exc.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps({"source_weight_bounds": {"SOURCE_1": [0, 100]}}), encoding="utf-8")
    with pytest.raises(ConfigRefusal) as exc:
        resolve_locked_config(CONFIG, inp, None, expected_kind=eng.CONFIG_KIND)
    assert exc.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"
    with pytest.raises(eng.DecisionError) as exc:
        eng.build_plan(_cfg(**{"decision_input.authority": "live"}))
    assert exc.value.code == "AUTHORITY_PLAN_ONLY_REQUIRED"


def _pulse(gaps, now="2026-01-15T14:00:00Z", **extra):
    return {"session_phase": "active", "now": now, "execution_cutoff": "2026-01-15T15:30:00Z",
            "guard_gaps_pct": gaps, "regime_inputs": {"reference_age_days": 1, "volatility_change_pct": 0,
                                                      "benchmark_change_pct": 0}, **extra}


def test_pulse_ratchet_levels_phases_and_monotone_reserve() -> None:
    rules = _cfg()["pulse"]
    full = {"ASSET_A": 0, "ASSET_B": 0, "ASSET_C": 0, "ASSET_D": 0}
    one = eng.evaluate_pulse(_pulse({**full, "ASSET_D": -2.7}), rules)
    assert one["triggered_guards"] == ["ASSET_D"] and one["reserve_pct"] == D(50)
    two = eng.evaluate_pulse(_pulse({**full, "ASSET_A": -1.6, "ASSET_D": -2.7}), rules)
    assert two["reserve_pct"] == D(100)
    three = eng.evaluate_pulse(_pulse({**full, "ASSET_B": -1.5, "ASSET_C": -2.5, "ASSET_D": -2.5}), rules)
    assert three["alert_count"] == 3 and three["reserve_pct"] == D(100) and three["alert_level"] == "ALERT"
    zero = eng.evaluate_pulse(_pulse({**full, "ASSET_A": 4, "ASSET_C": -2.49}), rules)
    assert zero["reserve_pct"] == D(0) and zero["regime_stance"] == "RISK_ON_GAP_UP"
    assert zero["alerts"][0]["severity"] == "critical"
    assert eng.evaluate_pulse(_pulse(full, now="2026-01-15T15:30:00Z"), rules)["phase"] == "active"
    assert eng.evaluate_pulse(_pulse(full, now="2026-01-15T15:30:01Z"), rules)["phase"] == "post"
    with pytest.raises(eng.DecisionError) as exc:
        eng.evaluate_pulse(_pulse(full, prior_phase="post"), rules)
    assert exc.value.code == "PHASE_REGRESSION_REFUSED"
    with pytest.raises(eng.DecisionError) as exc:
        eng.validate_ratchet_levels([0, 60, 50])
    assert exc.value.code == "PULSE_RATCHET_INVALID"
    degraded = eng.evaluate_pulse(_pulse({"ASSET_A": 0}), rules)
    assert degraded["alert_level"] == "DEGRADED_MISSING_DATA"

    ledger = {"confirmed_net_reductions": "100.01", "spent": 20, "pending": 5, "fees": 1}
    floor = max(D(45), D(10), D(50))
    first = eng.monotone_reserve(floor, ledger)
    assert first["reserved"] == D("50.01") and first["available"] == D("24.00")
    again = eng.monotone_reserve(floor, {**ledger, "previous_reserved": 60})
    assert again["reserved"] == D(60) and again["available"] == D("14.01")
    breach = eng.monotone_reserve(D(100), {**ledger, "previous_reserved": 0})
    assert breach["breach"] is True and breach["available"] == 0


def test_decision_ledger_select_resolve_and_tamper(tmp_path: Path) -> None:
    cfg = _cfg()
    bundle = eng.build_plan(cfg)["bundle"]
    ledger = eng.DecisionLedger(tmp_path / "ledger")
    prop = ledger.propose(bundle)
    assert ledger.propose(bundle)["sha256"] == prop["sha256"]
    sel = {"bundle_id": bundle["bundle_id"], "revision": 1, "proposal_sha256": bundle["proposal_sha256"],
           "option_id": "S5_SYN_GATED_BARBELL", "actor": "operator"}
    with pytest.raises(eng.DecisionError) as exc:
        ledger.select({**sel, "revision": 2}, max_note_chars=500)
    assert exc.value.code == "REVISION_STALE"
    with pytest.raises(eng.DecisionError) as exc:
        ledger.select({**sel, "proposal_sha256": "0" * 64}, max_note_chars=500)
    assert exc.value.code == "PROPOSAL_CHANGED"
    with pytest.raises(eng.DecisionError) as exc:
        ledger.select({**sel, "option_id": "S3_INDEPENDENT_ALLOCATE"}, max_note_chars=500)
    assert exc.value.code == "STRATEGY_FUNDING_INSUFFICIENT"
    with pytest.raises(eng.DecisionError) as exc:
        ledger.select({**sel, "custom_note": "x" * 501}, max_note_chars=500)
    assert exc.value.code == "CUSTOM_NOTE_TOO_LONG"
    choice = ledger.select(sel, max_note_chars=500)
    assert choice["seq"] == 1 and choice["authority"] == "plan_only"
    assert ledger.select(sel, max_note_chars=500)["sha256"] == choice["sha256"]
    with pytest.raises(eng.DecisionError) as exc:
        ledger.select({**sel, "option_id": "S1_HOLD"}, max_note_chars=500)
    assert exc.value.code == "ALREADY_SELECTED"
    with pytest.raises(eng.DecisionError) as exc:
        ledger.resolve({"bundle_id": bundle["bundle_id"], "status": "consumed"})
    assert exc.value.code == "IF_MATCH_REQUIRED"
    with pytest.raises(eng.DecisionError) as exc:
        ledger.resolve({"bundle_id": bundle["bundle_id"], "status": "consumed", "if_match": "f" * 64})
    assert exc.value.code == "CHOICE_CHANGED"
    done = ledger.resolve({"bundle_id": bundle["bundle_id"], "status": "consumed", "if_match": choice["sha256"]})
    assert done["seq"] == 2
    assert ledger.resolve({"bundle_id": bundle["bundle_id"], "status": "consumed", "if_match": choice["sha256"]})["sha256"] == done["sha256"]
    with pytest.raises(eng.DecisionError) as exc:
        ledger.resolve({"bundle_id": bundle["bundle_id"], "status": "dismissed", "if_match": choice["sha256"]})
    assert exc.value.code == "ALREADY_RESOLVED"
    verdict = ledger.verify()
    assert verdict["decisions"]["ok"] is True and verdict["decisions"]["rows"] == 2

    path = tmp_path / "ledger" / "decisions.jsonl"
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"consumed", b"dismissed", 1))
    assert ledger.verify()["decisions"]["ok"] is False


def test_cli_plan_determinism_out_dir_render_html_and_gate(tmp_path: Path) -> None:
    digests = set()
    for _ in range(3):
        run = _cli("--config-json", str(CONFIG), "plan")
        assert run.returncode == 0, run.stderr.decode("utf-8")
        digests.add(hashlib.sha256(run.stdout).hexdigest())
    assert len(digests) == 1
    doc = json.loads(run.stdout.decode("utf-8"))
    assert doc["receipt"]["orders_submitted"] is False and doc["receipt"]["authority"] == "plan_only"
    assert doc["pre_action_gate"]["ok"] is True

    out_dir = tmp_path / "run1"
    ledger_dir = tmp_path / "ledger"
    run = _cli("--config-json", str(CONFIG), "--set", f"ledger.dir={ledger_dir.as_posix()}", "plan", "--out-dir", str(out_dir))
    assert run.returncode == 0, run.stderr.decode("utf-8")
    files = json.loads(run.stdout.decode("utf-8"))["files"]
    assert set(files) == {"plan.json", "receipt.json"}
    assert hashlib.sha256((out_dir / "plan.json").read_bytes()).hexdigest() == files["plan.json"]
    again = _cli("--config-json", str(CONFIG), "plan", "--out-dir", str(out_dir))
    assert again.returncode == 2 and b"OUT_DIR_EXISTS" in again.stderr
    verify = _cli("--config-json", str(CONFIG), "--set", f"ledger.dir={ledger_dir.as_posix()}", "verify-ledger")
    assert verify.returncode == 0 and json.loads(verify.stdout.decode("utf-8"))["proposals"]["rows"] == 1

    html_out = tmp_path / "decision.html"
    run = _cli("--config-json", str(CONFIG), "render-html", "--out", str(html_out))
    assert run.returncode == 0, run.stderr.decode("utf-8")
    text = html_out.read_text(encoding="utf-8")
    assert "http://" not in text and "https://" not in text
    assert 'id="pwos-decision-data">{}</script>' not in text and "S5_SYN_GATED_BARBELL" in text

    blocked = _cli("--config-json", str(CONFIG), "--set", "decision_input.pre_action_receipt.overall_verdict=HOLD_REGIME_CHANGE", "plan")
    assert blocked.returncode == 2 and b"RECEIPT_HARD_BLOCKED" in blocked.stderr
    locked = _cli("--config-json", str(CONFIG), "--set", "authority=live", "plan")
    assert locked.returncode == 2 and b"LOCKED_KEY_OVERRIDE_REFUSED" in locked.stderr
