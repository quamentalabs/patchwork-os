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


# ---------------------------------------------------------------------------
# R2 regressions: final post-adjustment amounts (F01, F02), blocked options (F12),
# session-bound pulse ratchet and preview/persisted separation.
# ---------------------------------------------------------------------------

def _options(bundle):
    return {o["option_id"]: o for o in bundle["options"]}


def _final_totals(option):
    return (eng.tb.tranche_totals(option["tranches"], "reduce_amounts"),
            eng.tb.tranche_totals(option["tranches"], "allocate_amounts"))


@pytest.mark.parametrize("sets", [{}, {"decision_input.prior_retain_pct": 85}, {"decision_input.prior_retain_pct": 90},
                                  {"capacity.max_group_share_pct": 35},
                                  {"decision_input.prior_retain_pct": 91, "capacity.max_group_share_pct": 100}])
def test_every_selectable_option_respects_final_leg_caps(sets) -> None:
    cfg = _cfg(**sets)
    bundle = eng.build_plan(cfg)["bundle"]
    limits = bundle["limits"]
    for option in bundle["options"]:
        if not option["selectable"] or option["option_id"] == "S1_HOLD":
            continue
        reduce_totals, allocate_totals = _final_totals(option)
        check = eng.tb.verify_final_amounts(reduce_totals, allocate_totals, caps=limits["caps_after_rules"],
                                            groups=limits["groups"], max_group_share_pct=limits["max_group_share_pct"])
        assert check["ok"], (option["option_id"], check["violations"])
    assert _options(bundle)[bundle["recommended_option_id"]]["selectable"] is True
    assert eng.validate_bundle(bundle, cfg)["ok"] is True


def test_cap_overrun_blocks_reduce_option_and_falls_back_to_hold() -> None:
    within = _options(eng.build_plan(_cfg(**{"decision_input.prior_retain_pct": 85}))["bundle"])
    assert within["S2_INDEPENDENT_REDUCE"]["selectable"] is True
    for sets in ({"decision_input.prior_retain_pct": 90},
                 {"decision_input.prior_retain_pct": 91, "capacity.max_group_share_pct": 100}):
        bundle = eng.build_plan(_cfg(**sets))["bundle"]
        s2 = _options(bundle)["S2_INDEPENDENT_REDUCE"]
        assert s2["selectable"] is False and s2["blocked_reason"] == "LEG_CAP_EXCEEDED"
        assert bundle["recommended_option_id"] == "S1_HOLD"


def test_barbell_reserve_share_is_checked_on_final_amounts() -> None:
    base = eng.build_plan(_cfg())["bundle"]
    s5 = _options(base)["S5_SYN_GATED_BARBELL"]
    assert base["recommended_option_id"] == "S5_SYN_GATED_BARBELL"
    reduce_totals, allocate_totals = _final_totals(s5)
    reserve = base["limits"]["reserve_assets"]
    check = eng.tb.verify_final_amounts(reduce_totals, allocate_totals, reserve_assets=reserve,
                                        min_reserve_pct=base["reserve_pct"], self_funded=True)
    assert check["ok"] and check["reserve_share_pct"] >= D(base["reserve_pct"])

    share = eng.build_plan(_cfg(**{"capacity.max_group_share_pct": 35}))["bundle"]
    s5 = _options(share)["S5_SYN_GATED_BARBELL"]
    assert s5["selectable"] is False and s5["blocked_reason"] == "RESERVE_SHARE_INSUFFICIENT"
    assert share["recommended_option_id"] != "S5_SYN_GATED_BARBELL"
    preview_reduce = eng.tb.tranche_totals(s5["blocked_preview"]["tranches"], "reduce_amounts")
    preview_alloc = eng.tb.tranche_totals(s5["blocked_preview"]["tranches"], "allocate_amounts")
    short = eng.tb.verify_final_amounts(preview_reduce, preview_alloc, reserve_assets=reserve, min_reserve_pct=50)
    assert [v["code"] for v in short["violations"]] == ["RESERVE_SHARE_INSUFFICIENT"]


def test_verify_final_amounts_codes() -> None:
    tb = eng.tb
    assert tb.verify_final_amounts({"ASSET_A": D(15)}, {}, caps={"ASSET_A": D(10)})["violations"][0]["code"] == "LEG_CAP_EXCEEDED"
    assert tb.verify_final_amounts({"ASSET_X": D(1)}, {}, caps={})["violations"][0]["code"] == "LEG_CAP_EXCEEDED"
    grouped = tb.verify_final_amounts({"ASSET_A": D(30), "ASSET_B": D(10)}, {}, groups={"ASSET_A": "G1", "ASSET_B": "G2"},
                                      max_group_share_pct=50)
    assert [v["code"] for v in grouped["violations"]] == ["GROUP_SHARE_EXCEEDED"]
    reserve = tb.verify_final_amounts({"ASSET_A": D(40)}, {"BUFFER_UNIT": D(10), "ASSET_B": D(30)},
                                      reserve_assets=["BUFFER_UNIT"], min_reserve_pct=50, self_funded=True)
    assert [v["code"] for v in reserve["violations"]] == ["RESERVE_SHARE_INSUFFICIENT"]
    assert reserve["reserve_share_pct"] == D(25) and reserve["required_reserve"] == D(20)
    unfunded = tb.verify_final_amounts({"ASSET_A": D(10)}, {"ASSET_B": D("10.01")}, self_funded=True)
    assert [v["code"] for v in unfunded["violations"]] == ["SELF_FUNDING_INSUFFICIENT"]
    ok = tb.verify_final_amounts({"ASSET_A": D(40)}, {"BUFFER_UNIT": D(20), "ASSET_B": D(20)}, caps={"ASSET_A": D(40)},
                                 reserve_assets=["BUFFER_UNIT"], min_reserve_pct=50, self_funded=True)
    assert ok["ok"] is True and ok["violations"] == []


def test_validate_paired_plan_rechecks_recorded_constraints() -> None:
    bundle = eng.build_plan(_cfg())["bundle"]
    plan = copy.deepcopy(_options(bundle)["S5_SYN_GATED_BARBELL"]["plan"])
    assert eng.tb.validate_paired_plan(plan)["constraints_checked"]
    asset = sorted(plan["tranches"][0]["reduce_amounts"])[0]
    plan["constraints"]["leg_caps"] = {**plan["constraints"]["leg_caps"], asset: "0.01"}
    with pytest.raises(eng.tb.TrancheError) as exc:
        eng.tb.validate_paired_plan(plan)
    assert exc.value.code == "LEG_CAP_EXCEEDED"
    plan["constraints"] = ["not", "a", "mapping"]
    with pytest.raises(eng.tb.TrancheError) as exc:
        eng.tb.validate_paired_plan(plan)
    assert exc.value.code == "PLAN_CONSTRAINTS_INVALID"


def test_blocked_option_has_zero_effective_amounts_and_separate_preview(tmp_path: Path) -> None:
    cfg = _cfg()
    bundle = eng.build_plan(cfg)["bundle"]
    s3 = _options(bundle)["S3_INDEPENDENT_ALLOCATE"]
    assert s3["selectable"] is False and s3["budgets_zeroed"] is True
    assert sum(D(str(t["budget_pct"])) for t in s3["tranches"]) == 0
    assert all(not t["reduce_amounts"] and not t["allocate_amounts"] and t["action"] == "BLOCKED" for t in s3["tranches"])
    assert s3["targets"] == {"reduce": [], "allocate": []} and D(str(s3["turnover_pct"])) == 0
    preview = s3["blocked_preview"]
    assert preview["authority"] == "preview_only_not_selectable"
    assert sum(D(str(t["budget_pct"])) for t in preview["tranches"]) > 0
    ledger = eng.DecisionLedger(tmp_path / "ledger")
    ledger.propose(bundle)
    with pytest.raises(eng.DecisionError) as exc:
        ledger.select({"bundle_id": bundle["bundle_id"], "revision": 1, "proposal_sha256": bundle["proposal_sha256"],
                       "option_id": "S3_INDEPENDENT_ALLOCATE", "actor": "operator"}, max_note_chars=500)
    assert exc.value.code == "STRATEGY_FUNDING_INSUFFICIENT"

    unzeroed = copy.deepcopy(bundle)
    _options(unzeroed)["S3_INDEPENDENT_ALLOCATE"]["tranches"][0]["budget_pct"] = D(10)
    with pytest.raises(eng.DecisionError) as exc:
        eng.validate_bundle(unzeroed, cfg)
    assert exc.value.code == "STRATEGY_BLOCKED_NOT_ZEROED"
    over = copy.deepcopy(bundle)
    s2 = _options(over)["S2_INDEPENDENT_REDUCE"]
    first = s2["tranches"][0]
    asset = sorted(first["reduce_amounts"])[0]
    first["reduce_amounts"][asset] = D(str(over["limits"]["caps_after_rules"][asset])) + 1
    with pytest.raises(eng.DecisionError) as exc:
        eng.validate_bundle(over, cfg)
    assert exc.value.code == "STRATEGY_LEG_CAP_EXCEEDED"


def test_session_and_phase_inputs_match_exactly() -> None:
    rules = _cfg()["pulse"]
    full = {"ASSET_A": 0, "ASSET_B": 0, "ASSET_C": 0, "ASSET_D": 0}
    for extra, code in (({"session_phase": " active"}, "PHASE_INPUT_INVALID"),
                        ({"session_phase": "Active"}, "PHASE_INPUT_INVALID"),
                        ({"prior_phase": "pre "}, "PHASE_INPUT_INVALID"),
                        ({"prior_phase": 0}, "PHASE_INPUT_INVALID"),
                        ({"session_id": "s-1 "}, "SESSION_ID_INVALID"),
                        ({"session_id": " s-1"}, "SESSION_ID_INVALID"),
                        ({"session_id": ""}, "SESSION_ID_INVALID")):
        with pytest.raises(eng.DecisionError) as exc:
            eng.evaluate_pulse(_pulse(full, **extra), rules)
        assert exc.value.code == code, extra
    with pytest.raises(eng.DecisionError) as exc:
        eng.evaluate_pulse(_pulse(full), rules, session_state={"rows": 0})
    assert exc.value.code == "SESSION_ID_REQUIRED"
    assert eng.evaluate_pulse(_pulse(full, session_phase="closed"), rules)["phase"] == "skipped"


def test_ledger_session_ratchet_never_loosens_reserve_or_phase(tmp_path: Path) -> None:
    rules = _cfg()["pulse"]
    full = {"ASSET_A": 0, "ASSET_B": 0, "ASSET_C": 0, "ASSET_D": 0}
    ledger = eng.DecisionLedger(tmp_path / "ledger")
    assert ledger.session_state("s-1")["rows"] == 0 and not (tmp_path / "ledger").exists()
    tight = eng.evaluate_pulse(_pulse({**full, "ASSET_A": -1.6, "ASSET_D": -2.7}, session_id="s-1"), rules,
                               session_state=ledger.session_state("s-1"))
    assert tight["reserve_pct"] == D(100) and tight["session"]["ratchet"] == "ledger"
    row = ledger.record_pulse("s-1", tight, "policy")
    assert ledger.record_pulse("s-1", tight, "policy")["sha256"] == row["sha256"]
    # A different spelling of the same session id (case) reads the same ratchet.
    held = ledger.session_state("S-1")
    assert held["rows"] == 1 and held["reserve_pct"] == D(100) and held["phase"] == "active"
    calm = eng.evaluate_pulse(_pulse(full, session_id="S-1"), rules, session_state=held)
    assert calm["reserve_pct"] == D(100) and calm["session"]["reserve_held_by_session"] is True
    unbound = eng.evaluate_pulse(_pulse(full, session_id="S-1"), rules)
    assert unbound["reserve_pct"] == D(0) and unbound["session"]["ratchet"] == "unbound_no_ledger"
    post = eng.evaluate_pulse(_pulse(full, session_id="s-1", now="2026-01-15T15:31:00Z"), rules, session_state=held)
    ledger.record_pulse("s-1", post, "policy")
    with pytest.raises(eng.DecisionError) as exc:
        eng.evaluate_pulse(_pulse(full, session_id="s-1"), rules, session_state=ledger.session_state("s-1"))
    assert exc.value.code == "PHASE_REGRESSION_REFUSED"
    verdict = ledger.verify()
    assert verdict["pulses"]["ok"] is True and verdict["pulses"]["rows"] == 2


def test_cli_refuses_invalid_arguments_before_any_write(tmp_path: Path) -> None:
    ledger_dir = tmp_path / "ledger"
    set_ledger = ("--set", f"ledger.dir={ledger_dir.as_posix()}")
    no_out = _cli("--config-json", str(CONFIG), *set_ledger, "render-html")
    assert no_out.returncode == 2 and b"OUT_REQUIRED" in no_out.stderr
    stray = _cli("--config-json", str(CONFIG), *set_ledger, "plan", "--out", str(tmp_path / "x.html"))
    assert stray.returncode == 2 and b"OPTION_INVALID" in stray.stderr
    bad_sid = _cli("--config-json", str(CONFIG), *set_ledger, "--set", 'decision_input.pulse.session_id=" s-1"', "plan")
    assert bad_sid.returncode == 2 and b"SESSION_ID_INVALID" in bad_sid.stderr
    assert not ledger_dir.exists()


def test_cli_persistence_block_separates_preview_from_persisted(tmp_path: Path) -> None:
    preview = json.loads(_cli("--config-json", str(CONFIG), "plan").stdout.decode("utf-8"))
    assert preview["persistence"]["persisted"] is False and preview["persistence"]["mode"] == "preview_unpersisted"
    assert preview["persistence"]["proposal_row_sha256"] is None
    ledger_dir = tmp_path / "ledger"
    run = _cli("--config-json", str(CONFIG), "--set", f"ledger.dir={ledger_dir.as_posix()}",
               "--set", 'decision_input.pulse.session_id="s-1"', "plan")
    assert run.returncode == 0, run.stderr.decode("utf-8")
    doc = json.loads(run.stdout.decode("utf-8"))
    persisted = doc["persistence"]
    assert persisted["persisted"] is True and persisted["mode"] == "persisted_proposal"
    assert len(persisted["proposal_row_sha256"]) == 64
    assert persisted["proposal_row_sha256"] == doc["receipt"]["proposal_row_sha256"]
    assert persisted["proposal_sha256"] == doc["bundle"]["proposal_sha256"]
    assert doc["pulse"]["session"]["checkpoint_sha256"]
    verify = json.loads(_cli("--config-json", str(CONFIG), "--set", f"ledger.dir={ledger_dir.as_posix()}",
                             "verify-ledger").stdout.decode("utf-8"))
    assert verify["ok"] is True and verify["pulses"]["rows"] == 1


def _export_harness(html: str, option_id: str) -> dict:
    import re
    import shutil
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed; the export gate JavaScript is not_run")
    data = re.search(r'<script type="application/json" id="pwos-decision-data">(.*?)</script>', html, re.S).group(1)
    funcs = re.search(r"(  function exportGate\(d\) \{.*?)  var gate = exportGate\(data\);", html, re.S).group(1)
    script = (funcs + "\nvar data = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
              f"process.stdout.write(JSON.stringify({{gate: exportGate(data), doc: selectionDoc(data, {json.dumps(option_id)})}}));\n")
    run = subprocess.run([node, "-e", script], input=data.encode("utf-8"), capture_output=True, shell=False,
                         creationflags=NO_WINDOW, timeout=60)
    assert run.returncode == 0, run.stderr.decode("utf-8")
    return json.loads(run.stdout.decode("utf-8"))


def test_html_export_requires_persisted_proposal(tmp_path: Path) -> None:
    preview_out = tmp_path / "preview.html"
    assert _cli("--config-json", str(CONFIG), "render-html", "--out", str(preview_out)).returncode == 0
    preview = _export_harness(preview_out.read_text(encoding="utf-8"), "S5_SYN_GATED_BARBELL")
    assert preview["gate"] == {"ok": False, "reason": "PREVIEW_NOT_PERSISTED"} and preview["doc"] is None

    persisted_out = tmp_path / "persisted.html"
    run = _cli("--config-json", str(CONFIG), "--set", f"ledger.dir={(tmp_path / 'ledger').as_posix()}",
               "render-html", "--out", str(persisted_out))
    assert run.returncode == 0, run.stderr.decode("utf-8")
    html = persisted_out.read_text(encoding="utf-8")
    persisted = _export_harness(html, "S5_SYN_GATED_BARBELL")
    assert persisted["gate"]["ok"] is True
    selection = persisted["doc"]["selection"]
    assert selection["option_id"] == "S5_SYN_GATED_BARBELL" and selection["actor"] == "operator"
    assert _export_harness(html, "S3_INDEPENDENT_ALLOCATE")["doc"] is None
    sel_file = tmp_path / "sel.json"
    sel_file.write_text(json.dumps(persisted["doc"]), encoding="utf-8")
    chosen = _cli("--config-json", str(CONFIG), "--input-json", str(sel_file),
                  "--set", f"ledger.dir={(tmp_path / 'ledger').as_posix()}", "select")
    assert chosen.returncode == 0, chosen.stderr.decode("utf-8")
