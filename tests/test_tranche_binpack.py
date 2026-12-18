# SPDX-License-Identifier: Apache-2.0
"""Capacity pool, basket search, cent splitting and paired tranche invariants."""
from __future__ import annotations

import copy
from decimal import Decimal as D

import pytest

from patchwork_os import tranche_binpack as tb


def _pos(asset, qty, price, **kw):
    return {"asset": asset, "side": "long", "qty": qty, "qty_available": qty, "price": price,
            "mark_value": qty * price, **kw}


def test_minimum_retain_capacity_cases() -> None:
    retain_25 = tb.retain_pct_from_fraction("0.25")
    row = tb.position_capacity(_pos("ASSET_A", 120, 1), retain_pct=retain_25, residual_unit="0.10", min_reducible="2.0")
    assert row["cap"] == D("30") and row["eligible"] is True and row["min_retained_qty"] == D("90")
    row = tb.position_capacity(_pos("ASSET_A", 120, 1), retain_pct=tb.retain_pct_from_fraction("0.75"),
                               residual_unit="0.10", min_reducible="2.0")
    assert row["cap"] == D("90")
    # Value below the residual unit leaves nothing reducible.
    tiny = tb.position_capacity({"asset": "ASSET_B", "qty": "0.000878", "qty_available": "0.000878", "price": 100,
                                 "mark_value": "0.0878"}, retain_pct=D(50), residual_unit="0.10", min_reducible="2.0")
    assert tiny["cap"] == 0 and tiny["eligible"] is False
    # Small positive cap below the minimum reducible amount is not eligible.
    small = tb.position_capacity({"asset": "ASSET_C", "qty": "0.000878", "qty_available": "0.000878", "price": "121.13",
                                  "mark_value": "0.106"}, retain_pct=D(50), residual_unit="0.10", min_reducible="2.0")
    assert small["cap"] < D("2.0") and small["eligible"] is False
    bad = tb.position_capacity(_pos("ASSET_D", 10, 1, qty_available=11), retain_pct=D(50), residual_unit="0.1", min_reducible=1)
    assert bad["cap"] == 0 and "AVAILABLE_EXCEEDS_QTY" in bad["reasons"]
    with pytest.raises(tb.TrancheError):
        tb.retain_pct_from_fraction(True)


def test_capacity_table_ratchet_duplicates_and_open_activity() -> None:
    positions = [_pos("ASSET_A", 100, 1), _pos("ASSET_A", 5, 1), _pos("ASSET_B", 100, 1)]
    table = tb.capacity_table(positions, max_reduce_fraction="0.5", residual_unit="0.1", min_reducible=2,
                              prior_retain_pct=80, prior_min_reducible=3)
    assert table["retain_pct"] == D(80) and table["min_reducible"] == D(3)
    assert table["limits"]["ASSET_A"]["cap"] == 0 and "DUPLICATE_ASSET" in table["limits"]["ASSET_A"]["reasons"]
    assert table["limits"]["ASSET_B"]["cap"] == D("20")
    uncertain = tb.capacity_table(positions[2:], max_reduce_fraction="0.5", residual_unit="0.1", min_reducible=2,
                                  open_activity_assets=["ASSET_B"])
    assert uncertain["status"] == "uncertain" and uncertain["limits"] == {}


def test_pool_feasibility_required_gross_and_coverage() -> None:
    five = ["ASSET_A", "ASSET_B", "ASSET_C", "ASSET_D", "ASSET_E"]
    assert tb.required_gross(five, 0, None, 10, 1) == D("50.00")
    assert tb.required_gross(five, 50, "BUFFER_UNIT", 10, 1) == D("100.00")
    with pytest.raises(tb.TrancheError) as exc:
        tb.required_gross([], 50, "BUFFER_UNIT", 10, 1)
    assert exc.value.code == "POOL_RESERVE_INCONSISTENT"
    caps = {"ASSET_A": D(55), "ASSET_B": D(50), "ASSET_C": D(10)}
    assert tb.coverage(caps, ["ASSET_A", "ASSET_B", "ASSET_C"], D(100))["sufficient"] is False
    assert tb.coverage(caps, ["ASSET_A", "ASSET_B", "ASSET_C"], D(100))["equal_weight"] == D(30)
    assert tb.coverage(caps, ["ASSET_A", "ASSET_B"], D(100))["sufficient"] is True


def test_rank_reduce_candidates_and_equal_weight_basket() -> None:
    values = {"ASSET_A": 100, "ASSET_B": 100, "ASSET_C": 100, "ASSET_D": 100, "ASSET_G": 120,
              "ASSET_H": 100, "ASSET_I": 100, "ASSET_J": 100}
    positions = [_pos(a, v, 1) for a, v in values.items()]
    caps = {a: D(50) for a in values}
    out = tb.rank_reduce_candidates(
        positions, caps, allocate_assets=["ASSET_A"], buffer_assets=["ASSET_B"],
        candidates=list(values) + ["ASSET_E"],
        scores={"ASSET_A": D(-90), "ASSET_C": D(-10), "ASSET_D": D(-35)}, preference=["ASSET_H"])
    assert out["ranked"][:5] == ["ASSET_D", "ASSET_C", "ASSET_G", "ASSET_H", "ASSET_I"]
    rules = {r["asset"]: r["rule"] for r in out["rejects"]}
    assert rules == {"ASSET_A": "ALLOCATE_OR_BUFFER", "ASSET_B": "ALLOCATE_OR_BUFFER", "ASSET_E": "NOT_HELD"}

    protected = tb.rank_reduce_candidates(positions, caps, allocate_assets=[], buffer_assets=[],
                                          scores={"ASSET_G": D(20)}, protect_score_above=15, tranche_minimum=60)
    rules = {r["asset"]: r["rule"] for r in protected["rejects"]}
    assert rules["ASSET_G"] == "PROTECTED_HIGH_SCORE" and rules["ASSET_C"] == "TRANCHE_MINIMUM"

    basket = tb.search_equal_weight_basket(["ASSET_A", "ASSET_B", "ASSET_C"],
                                           {"ASSET_A": D(10), "ASSET_B": D(55), "ASSET_C": D(50)},
                                           [D(50), D(100)], basket_limit=5)
    assert basket["selected"] == ["ASSET_B", "ASSET_C"] and basket["target"] == D(100) and basket["feasible"]
    infeasible = tb.search_equal_weight_basket(["ASSET_A"], {"ASSET_A": D(1)}, [D(100)], basket_limit=5)
    assert infeasible["feasible"] is False and infeasible["selected"] == ["ASSET_A"]


def test_cent_splitting_and_min_leg_consolidation() -> None:
    parts = tb.split_cents("10.03", 10)
    assert parts[:3] == [D("1.01")] * 3 and parts[3:] == [D("1.00")] * 7 and sum(parts) == D("10.03")
    with pytest.raises(tb.TrancheError) as exc:
        tb.split_cents("10.005", 10)
    assert exc.value.code == "SUBCENT_BUDGET"
    leg = tb.leg_schedule("5.00", 10, "1.00")
    assert leg["consolidated"] is True and leg["parts"][0] == D("5.00") and sum(leg["parts"]) == D("5.00")
    last = tb.leg_schedule("5.00", 10, "1.00", consolidate_to="last")
    assert last["parts"][-1] == D("5.00")
    assert tb.leg_schedule("20.00", 10, "1.00")["consolidated"] is False


def test_paired_planner_invariants_and_tamper_refusals() -> None:
    plan = tb.plan_paired_tranches({"ASSET_A": "30.00", "ASSET_C": "30.00"}, {"ASSET_J": "10.00", "BUFFER_UNIT": "50.00"},
                                   tranche_count=10, min_leg="1.00", times=[f"1{i}:00" for i in range(10)])
    assert len(plan["tranches"]) == 10
    for t in plan["tranches"]:
        assert t["action"] == tb.PAIRED_ACTION
        assert not set(t["reduce_assets"]) & set(t["allocate_assets"])
        assert set(t["assets"]) == set(t["reduce_assets"]) | set(t["allocate_assets"])
    assert tb.validate_paired_plan(plan)["allocate_total"] == D("60.00")

    with pytest.raises(tb.TrancheError) as exc:
        tb.plan_paired_tranches({"ASSET_A": "10.00"}, {"ASSET_A": "5.00"}, tranche_count=2, min_leg="1")
    assert exc.value.code == "REDUCE_ALLOCATE_OVERLAP"
    with pytest.raises(tb.TrancheError) as exc:
        tb.plan_paired_tranches({"ASSET_A": "10.00"}, {}, tranche_count=2, min_leg="1")
    assert exc.value.code == "PAIRED_TRANCHE_INCOMPLETE"

    hidden = copy.deepcopy(plan)
    hidden["tranches"][0]["assets"].append("ASSET_Z")
    with pytest.raises(tb.TrancheError) as exc:
        tb.validate_paired_plan(hidden)
    assert exc.value.code == "PAIRED_ASSETS_MISMATCH"
    overlap = copy.deepcopy(plan)
    overlap["tranches"][1]["allocate_assets"].append("ASSET_A")
    overlap["tranches"][1]["assets"] = sorted(set(overlap["tranches"][1]["assets"]))
    with pytest.raises(tb.TrancheError) as exc:
        tb.validate_paired_plan(overlap)
    assert exc.value.code == "REDUCE_ALLOCATE_OVERLAP"
    order = copy.deepcopy(plan)
    order["tranches"][2]["execution_order"] = "allocate_first"
    with pytest.raises(tb.TrancheError) as exc:
        tb.validate_paired_plan(order)
    assert exc.value.code == "PAIRED_EXECUTION_ORDER_INVALID"
    with pytest.raises(tb.TrancheError) as exc:
        tb.plan_paired_tranches({"ASSET_A": "1.00"}, {"ASSET_J": "50.00"}, tranche_count=2, min_leg="0.01")
    assert exc.value.code == "ALLOCATE_EXCEEDS_PROCEEDS"


def test_momentum_group_share_schedule_and_first_fit_decreasing() -> None:
    caps = {"ASSET_A": D(40), "ASSET_B": D(40), "ASSET_C": D(40)}
    out, notes = tb.apply_momentum_halving(
        caps, {"ASSET_A": {"session_change_pct": 3, "unrealized_gain": True},
               "ASSET_B": {"session_change_pct": 3, "unrealized_gain": False}},
        session_change_pct_above=2, require_unrealized_gain=True, factor="0.5")
    assert out == {"ASSET_A": D("20.00"), "ASSET_B": D(40), "ASSET_C": D(40)}
    assert {"asset": "ASSET_C", "rule": "MOMENTUM_DATA_MISSING", "applied": False} in notes

    capped, gnotes = tb.apply_group_share_cap({"ASSET_A": D(30), "ASSET_B": D(30), "ASSET_C": D(20), "ASSET_D": D(20)},
                                              {"ASSET_A": "G1", "ASSET_B": "G1", "ASSET_C": "G2", "ASSET_D": "G3"},
                                              max_group_share_pct=50)
    total = sum(capped.values())
    assert capped["ASSET_A"] + capped["ASSET_B"] <= total / 2 and gnotes[0]["group"] == "G1"
    with pytest.raises(tb.TrancheError):
        tb.apply_group_share_cap({"ASSET_A": D(1), "ASSET_B": D(1)}, {"ASSET_A": "G1", "ASSET_B": "G2"}, max_group_share_pct=10)

    assert tb.schedule_slots(tb.hhmm_to_minute("08:00"), tb.hhmm_to_minute("17:00"), 3,
                             interval_min=35, cutoff_buffer_min=30, lead_min=15) == ["15:05", "15:40", "16:15"]
    assert tb.schedule_slots(600, 640, 10, interval_min=35, cutoff_buffer_min=30, lead_min=15) == []

    bins = tb.first_fit_decreasing({"ASSET_A": 6, "ASSET_B": 5, "ASSET_C": 4, "ASSET_D": 3}, 9)
    assert [b["items"] for b in bins] == [["ASSET_A", "ASSET_D"], ["ASSET_B", "ASSET_C"]]
    with pytest.raises(tb.TrancheError) as exc:
        tb.first_fit_decreasing({"ASSET_A": 10}, 9)
    assert exc.value.code == "ITEM_EXCEEDS_BIN"


def test_cli_split_reads_min_leg_and_count_from_config(capsys) -> None:
    import json
    from pathlib import Path

    config = Path(__file__).resolve().parents[1] / "config" / "decision_cmd.example.json"
    assert tb.main(["--config-json", str(config), "--set", "total=10.03", "--set", "count=10", "split"]) == 0
    out = json.loads(capsys.readouterr().out)
    parts = [D(p) for p in out["result"]["parts"]]
    assert out["ok"] is True and out["authority"] == "plan_only"
    assert len(parts) == 10 and sum(parts) == D("10.03")
    # Without --set count the tranche count is taken from the config, never a code default.
    assert tb.main(["--config-json", str(config), "--set", "total=5", "split"]) == 0
    out = json.loads(capsys.readouterr().out)
    expected = json.loads(config.read_text(encoding="utf-8"))["tranches"]["count"]
    assert len(out["result"]["parts"]) == expected


def test_cli_refuses_locked_override_and_empty_plan(capsys) -> None:
    import json
    from pathlib import Path

    config = Path(__file__).resolve().parents[1] / "config" / "decision_cmd.example.json"
    assert tb.main(["--config-json", str(config), "--set", "authority=execute", "split"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "LOCKED_KEY_OVERRIDE_REFUSED"
    assert tb.main(["split"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "CONFIG_REQUIRED"
    assert tb.main(["--config-json", str(config), "validate-plan"]) == 2
    assert json.loads(capsys.readouterr().err)["ok"] is False
