# SPDX-License-Identifier: Apache-2.0
"""End-to-end invariants for plan gates, allocation, events, mirrors and runtime state."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path

import pytest

from patchwork_os import cli, web
from patchwork_os import cockpit_contracts as contracts
from patchwork_os import cockpit_v2_runtime as cockpit
from patchwork_os import decision_cmd_engine as engine
from patchwork_os import domain_cmd_store as domain
from patchwork_os import machine_sync as ms
from patchwork_os import resource_mirror as rm
from patchwork_os import runtime_hook_adapter as hooks
from patchwork_os import tranche_binpack as tb
from patchwork_os.config_loader import ConfigRefusal, resolve_locked_config
from patchwork_os.hash_chain_ledger import HashChainLedger, LedgerError

ROOT = Path(__file__).resolve().parents[1]
COCKPIT_CONFIG = ROOT / "config" / "cockpit_v2.example.json"
DECISION_CONFIG = ROOT / "config" / "decision_cmd.example.json"
WINDOW = "2026-01-15T14:05:00Z"
OBSERVED = "2026-01-15T14:00:00Z"
DEADLINE = "2026-01-15T14:02:00Z"


def _decision(*pairs, **overlay):
    return resolve_locked_config(DECISION_CONFIG, overlay, pairs, expected_kind=engine.CONFIG_KIND)


def _delta(cfg, plan, pct=16, stops=(), observed=OBSERVED):
    return engine.evaluate_pre_step_delta(cfg, plan, [{"delta_pct": pct}], stops,
                                          observed_utc=observed, window_utc=WINDOW)


@pytest.mark.parametrize("pct,stops,verdict", [
    (15, [], "AUTO_APPLY_WITHIN_BAND"), (-15, [], "AUTO_APPLY_WITHIN_BAND"),
    ("-15.01", [], "OPERATOR_CHOICE_REQUIRED"), (0, ["pause"], "HOLD_OR_REVISE"),
    (18, ["pause"], "HOLD_OR_REVISE"),
])
def test_pre_step_band_and_hard_stops(pct, stops, verdict):
    row = _delta(_decision(), {}, pct, stops)
    assert row["verdict"] == verdict
    assert row["auto_apply_authorized"] is (verdict == "AUTO_APPLY_WITHIN_BAND")
    assert row["requires_operator_choice"] is (verdict == "OPERATOR_CHOICE_REQUIRED")
    assert row["authority"] == "plan_only"
    if row["requires_operator_choice"]:
        assert row["choice_deadline_utc"] == DEADLINE


@pytest.mark.parametrize("changes,signed,gross,turnover,within", [
    ([30, -30], 0, 60, 30, False),
    ({"A": 90, "B": -90}, 0, 180, 90, False),
    ([14, 14, -14, -14], 0, 56, 28, False),
    ([10], 10, 10, 10, True),
    ([15, -15], 0, 30, 15, True),
    (["-8.1", "-7", "14.9"], "-0.2", 30, "15.1", False),
    ([15, "1e-28", -15], "1e-28", "30.0000000000000000000000000001", "15.0000000000000000000000000001", False),
])
def test_pre_step_band_uses_one_way_turnover(changes, signed, gross, turnover, within):
    row = engine.evaluate_pre_step_delta(_decision(), {}, changes, [], observed_utc=OBSERVED, window_utc=WINDOW)
    assert row["verdict"] == ("AUTO_APPLY_WITHIN_BAND" if within else "OPERATOR_CHOICE_REQUIRED")
    assert row["auto_apply_authorized"] is within
    assert row["requires_operator_choice"] is not within
    assert D(row["aggregate_delta_pct"]) == D(signed)
    assert D(row["net_delta"]) == abs(D(signed))
    assert D(row["gross_abs_delta"]) == D(gross)
    assert D(row["turnover_delta"]) == D(turnover)


@pytest.mark.parametrize("key,value", [
    ("incremental_auto_apply_delta_pct", 4.99), ("incremental_auto_apply_delta_pct", 30.01),
    ("operator_choice_timeout_minutes", 0), ("operator_choice_timeout_minutes", 11),
    ("operator_choice_timeout_minutes", True), ("operator_choice_timeout_minutes", 2.5),
])
def test_pre_step_config_refuses_invalid_bounds(key, value):
    with pytest.raises(engine.DecisionError):
        _delta(_decision(**{key: value}), {})


def test_overrides_cannot_move_envelope():
    cfg = _decision("incremental_auto_apply_delta_pct=5", incremental_auto_apply_delta_pct=30)
    row = engine.evaluate_pre_step_delta(cfg, {}, [3, 3], [], observed_utc=OBSERVED, window_utc=WINDOW)
    assert row["requires_operator_choice"]
    with pytest.raises(ConfigRefusal, match="LOCKED_KEY_OVERRIDE_REFUSED"):
        _decision("decision_bounds.incremental_auto_apply_delta_pct=[0,100]")
    with pytest.raises(engine.DecisionError):
        _delta(cfg, {}, "NaN")


@pytest.fixture
def proposal(tmp_path):
    cfg = _decision()
    store = engine.DecisionLedger(tmp_path)
    bundle = engine.build_plan(cfg)["bundle"]
    store.propose(bundle)
    return cfg, store, bundle


def _resolve(proposal, row, now=DEADLINE):
    cfg, store, bundle = proposal
    return engine.resolve_choice_at_deadline(store, bundle["bundle_id"], WINDOW, row, cfg, now_utc=now)


def test_execution_gate_rejects_offsetting_changes_before_deadline(proposal):
    cfg, store, bundle = proposal
    cfg["require_pre_step_delta"] = True
    delta = engine.evaluate_pre_step_delta(cfg, bundle, [28, -28], [], observed_utc=OBSERVED, window_utc=WINDOW)
    row = store.record_pre_step_delta(delta)
    with pytest.raises(engine.DecisionError, match="OPERATOR_CHOICE_REQUIRED"):
        engine.validate_execution_gate(cfg, bundle["bundle_id"], store=store, delta_record=row,
                                       window_utc=WINDOW, now_utc=OBSERVED)
    assert _resolve(proposal, row)["status"] == "TIMEOUT_FALLBACK_HIGHEST_ROI"


@pytest.mark.parametrize("required", [True, False])
@pytest.mark.parametrize("change", [2, 16])
def test_hard_stop_survives_clean_observation_until_ledgered_clearance(proposal, required, change):
    cfg, store, bundle = proposal
    cfg["require_pre_step_delta"] = required
    stop = store.record_pre_step_delta(_delta(cfg, bundle, 2, ["circuit_breaker"]))
    clean = _delta(cfg, bundle, change, observed="2026-01-15T14:00:01Z")
    saved = store.record_pre_step_delta(clean)
    assert saved["verdict"] == "HOLD_OR_REVISE" and not saved["auto_apply_authorized"]
    assert saved["hard_stop_reasons"] == [] and saved["held_by_sha256"] == stop["sha256"]
    reopened = engine.DecisionLedger(store.dir)
    row = saved if required else clean
    result = _resolve((cfg, reopened, bundle), row)
    assert result["status"] == "HOLD_OR_REVISE"
    assert not result["auto_apply_authorized"] and result["option_id"] is None
    with pytest.raises(engine.DecisionError, match="HOLD_OR_REVISE"):
        engine.validate_execution_gate(cfg, bundle["bundle_id"], store=reopened, delta_record=row,
                                       window_utc=WINDOW, now_utc=DEADLINE)

    event = reopened.record_hard_stop_clearance(bundle["bundle_id"], bundle["proposal_sha256"], WINDOW,
                                                clearance_evidence="review complete", actor="operator")
    assert event["kind"] == "hard_stop_clearance" and event["authority"] == "plan_only"
    assert event["stop_sha256"] == stop["sha256"] and event["prev_sha256"] == saved["sha256"]
    assert event["clearance_evidence"] == "review complete" and event["actor"] == "operator"
    assert store.deltas.rows(strict=True) == [stop, saved, event]
    assert store.record_pre_step_delta(clean) == saved
    result = engine.validate_execution_gate(cfg, bundle["bundle_id"], store=store, delta_record=row,
                                            window_utc=WINDOW, now_utc=DEADLINE)
    assert result["status"] == ("AUTO_APPLY_WITHIN_BAND" if change == 2 else "TIMEOUT_FALLBACK_HIGHEST_ROI")
    store.record_pre_step_delta(_delta(cfg, bundle, 2, ["pause"], observed="2026-01-15T14:00:02Z"))
    later = store.record_pre_step_delta(_delta(cfg, bundle, 2, observed="2026-01-15T14:00:03Z"))
    assert _resolve(proposal, later)["status"] == "HOLD_OR_REVISE"


def test_hard_stop_clearance_requires_evidence_actor_and_matching_window(proposal):
    cfg, store, bundle = proposal
    stop = store.record_pre_step_delta(_delta(cfg, bundle, 2, ["pause"]))
    args = {"bundle_id": bundle["bundle_id"], "proposal_sha256": bundle["proposal_sha256"],
            "window_utc": WINDOW, "clearance_evidence": "review complete", "actor": "operator"}
    for bad in ({"proposal_sha256": "0" * 64}, {"window_utc": DEADLINE}, {"clearance_evidence": ""},
                {"clearance_evidence": "  "}, {"clearance_evidence": None}, {"actor": " "}):
        with pytest.raises(engine.DecisionError):
            store.record_hard_stop_clearance(**{**args, **bad})
    assert store.deltas.rows(strict=True) == [stop]
    assert _resolve(proposal, _delta(cfg, bundle, 2))["status"] == "HOLD_OR_REVISE"


def test_hard_stop_clearance_cannot_be_replayed_for_a_later_stop(proposal):
    cfg, store, bundle = proposal
    store.record_pre_step_delta(_delta(cfg, bundle, 2, ["pause"]))
    event = store.record_hard_stop_clearance(bundle["bundle_id"], bundle["proposal_sha256"], WINDOW,
                                             "review complete", "operator")
    store.record_pre_step_delta(_delta(cfg, bundle, 2, ["pause"], observed="2026-01-15T14:00:01Z"))
    store.deltas.append(engine._strip_chain(event))
    with pytest.raises(engine.DecisionError, match="HARD_STOP_CLEARANCE_INVALID"):
        _resolve(proposal, _delta(cfg, bundle, 2, observed="2026-01-15T14:00:02Z"))


def test_hard_stop_is_scoped_to_proposal_and_window(proposal):
    cfg, store, bundle = proposal
    revised = engine.build_plan(_decision("decision_input.revision=2"))["bundle"]
    store.propose(revised)
    cfg["require_pre_step_delta"] = True
    store.record_pre_step_delta(_delta(cfg, bundle, 2, ["pause"]))
    clean = store.record_pre_step_delta(_delta(cfg, bundle, 2, observed="2026-01-15T14:00:01Z"))
    other = engine.evaluate_pre_step_delta(cfg, bundle, [2], [], observed_utc=OBSERVED, window_utc=DEADLINE)
    row = store.record_pre_step_delta(other)
    assert engine.resolve_choice_at_deadline(store, bundle["bundle_id"], DEADLINE, row, cfg,
                                             now_utc=OBSERVED)["auto_apply_authorized"]
    new = store.record_pre_step_delta(_delta(cfg, revised, 2))
    assert _resolve((cfg, store, revised), new)["auto_apply_authorized"]
    assert _resolve(proposal, clean)["status"] == "HOLD_OR_REVISE"


@pytest.mark.parametrize("observed,now,code", [
    (None, DEADLINE, "DELTA_OBSERVATION_REQUIRED"),
    ("2026-01-15T14:03:00Z", DEADLINE, "DELTA_FUTURE"),
    ("2026-01-15T12:00:00Z", DEADLINE, "DELTA_STALE"),
    (OBSERVED, "2026-01-15T14:05:01Z", "DEADLINE_WINDOW_EXPIRED"),
])
def test_deadline_rejects_invalid_time(proposal, observed, now, code):
    cfg, _, bundle = proposal
    row = _delta(cfg, bundle, observed=observed) if observed else {}
    with pytest.raises(engine.DecisionError, match=code):
        _resolve(proposal, row, now)


def test_deadline_waits_then_selects_only_a_plan(proposal):
    cfg, store, bundle = proposal
    row = _delta(cfg, bundle)
    assert _resolve(proposal, row, OBSERVED)["status"] == "OPERATOR_CHOICE_REQUIRED"
    for now in (DEADLINE, WINDOW):
        choice = _resolve(proposal, row, now)
        assert choice["status"] == "TIMEOUT_FALLBACK_HIGHEST_ROI"
        assert choice["option_id"] == bundle["recommended_option_id"]
        assert choice["authority"] == "plan_only" and not store.decisions.rows()
    stop = _delta(cfg, bundle, 1, ["hold"])
    assert _resolve(proposal, stop)["status"] == "HOLD_OR_REVISE"


@pytest.mark.parametrize("when,status", [(OBSERVED, "operator_selected"), (DEADLINE, "TIMEOUT_FALLBACK_HIGHEST_ROI")])
def test_choice_time_comes_from_ledger(proposal, when, status):
    cfg, store, bundle = proposal
    store.decisions._clock = lambda: datetime.fromisoformat(when)
    store.select({**bundle, "option_id": bundle["comparison_option_id"]}, max_note_chars=10)
    choice = _resolve(proposal, _delta(cfg, bundle))
    assert choice["status"] == status
    assert choice["option_id"] == bundle["comparison_option_id" if when == OBSERVED else "recommended_option_id"]


@pytest.mark.parametrize("risk,long_roi,baseline,expected", [
    (81, 60, "a", "z"), (80, 61, "a", "z"), (80, 60, "z", "z"), (80, 60, "blocked", "a"),
])
def test_deadline_tie_breakers(risk, long_roi, baseline, expected):
    rows = [{"option_id": "blocked", "selectable": False, "score": 100},
            {"option_id": "z", "selectable": True, "score": 70, "risk_containment": risk, "long_roi": long_roi},
            {"option_id": "a", "selectable": True, "score": 70, "risk_containment": 80, "long_roi": 60}]
    assert engine.highest_roi_option(rows, baseline) == expected
    assert engine.highest_roi_option(rows[::-1], baseline) == expected


def test_required_gate_rejects_inline_tampered_and_superseded_deltas(proposal):
    cfg, store, bundle = proposal
    cfg["require_pre_step_delta"] = True
    row = _delta(cfg, bundle, 3)
    with pytest.raises(engine.DecisionError, match="DELTA_STORE_REQUIRED"):
        _resolve((cfg, None, bundle), row)
    with pytest.raises(engine.DecisionError, match="DELTA_LEDGER_MISMATCH"):
        _resolve(proposal, row)
    saved = store.record_pre_step_delta(row)
    assert _resolve(proposal, saved)["status"] == "AUTO_APPLY_WITHIN_BAND"
    with pytest.raises(engine.DecisionError, match="DELTA_LEDGER_MISMATCH"):
        _resolve(proposal, {**saved, "aggregate_delta_pct": 1})
    stop = store.record_pre_step_delta(_delta(cfg, bundle, 3, ["interrupt"]))
    with pytest.raises(engine.DecisionError, match="DELTA_LEDGER_MISMATCH"):
        _resolve(proposal, saved)
    assert _resolve(proposal, stop)["status"] == "HOLD_OR_REVISE"
    path = store.deltas.path
    path.write_bytes(path.read_bytes().replace(b"interrupt", b"different"))
    assert not store.verify()["deltas"]["ok"]
    with pytest.raises(LedgerError):
        _resolve(proposal, stop)


def test_plan_gate_through_cli(proposal, tmp_path, capsys):
    cfg, store, bundle = proposal
    args = ["--config-json", str(DECISION_CONFIG), "--set", "require_pre_step_delta=true",
            "--set", f"decision_input.window_utc={WINDOW}", "plan"]
    assert engine.main(args) == 2
    assert "DELTA_STORE_REQUIRED" in capsys.readouterr().err
    args.extend(["--set", f"ledger.dir={tmp_path.as_posix()}"])
    saved = store.record_pre_step_delta(_delta(cfg, bundle, 3))
    doc = tmp_path / "input.json"
    doc.write_text(json.dumps({"decision_input": {"delta_record": saved}}), encoding="utf-8")
    assert engine.main([*args, "--input-json", str(doc)]) == 0
    assert json.loads(capsys.readouterr().out)["pre_step_gate"]["status"] == "AUTO_APPLY_WITHIN_BAND"


def test_alert_supersession_requires_clear_confirmed_positive_close():
    for count, confirmed, positive in [(1, True, True), (0, False, True), (0, True, False)]:
        out = engine.resolve_stale_pre_window_alert(count, confirmed, positive, True)
        assert out["pre_window_alert"] and not out["superseded_pre_window_alert"]
    cfg = _decision()
    pulse = cfg["decision_input"]["pulse"]
    pulse.update(guard_gaps_pct=dict.fromkeys(pulse["guard_gaps_pct"], 0), supplied_floor_pct=[],
                 pre_window_alert=True, close_alerts=[], close_confirmed=True, close_positive=True)
    out = engine.evaluate_pulse(pulse, cfg["pulse"])
    assert out["superseded_pre_window_alert"] and out["reserve_pct"] == 0
    pulse["close_positive"] = False
    assert engine.evaluate_pulse(pulse, cfg["pulse"])["reserve_pct"] == 50


def test_dual_bound_uses_funded_and_simple_exposure_without_reserves():
    cfg = _decision()
    sensitivity = {"source": 1, "low": 1, "high": 1.6, "buffer": 0}
    def check(mode, weights, guarded=False):
        return engine.exposure_guard(mode, guarded, {"source": 100}, weights, sensitivity, cfg,
                                     buffer_assets=["buffer"])
    weighted = {"low": 1, "high": 9, "buffer": 990}
    assert check("NORMAL", weighted)["ok"]
    for mode, guarded in [("STRESS", False), ("UNKNOWN", False), ("NORMAL", True)]:
        out = check(mode, weighted, guarded)
        assert out["simple_delta"] == D("0.3") and out["weighted_delta"] == D("0.54")
        assert not out["ok"]
    sensitivity["high"] = 1.8
    assert not check("STRESS", {"low": 9, "high": 1, "buffer": 990})["ok"]
    assert not check("NORMAL", {"unknown": 1})["ok"]
    cfg["risk_expansion_guard"]["max_normal_exposure_delta"] = 100
    with pytest.raises(engine.DecisionError):
        check("NORMAL", weighted)


def test_guard_rechecks_final_paired_plan_and_excludes_buffer():
    cfg = _decision()
    inp = cfg["decision_input"]
    base = engine.build_plan(cfg)
    for item in base["engines"]["allocate_basket"]:
        inp["sensitivity"][item] = 1.7
    inp["sensitivity"][cfg["buffer_assets"][0]] = 0
    out = engine.build_plan(cfg)["bundle"]
    assert out["options"][-1]["blocked_reason"].startswith("RISK_EXPANSION_BLOCKED")
    with pytest.raises(engine.DecisionError, match="RISK_EXPANSION_BLOCKED"):
        engine.validate_bundle(base["bundle"], cfg)


@pytest.mark.parametrize("count", [3, 7])
def test_capacity_weighting_and_exact_step_totals(count):
    caps = {"large": D(90), "small": D(10)}
    assert not tb.coverage(caps, list(caps), D(80))["sufficient"]
    assert tb.coverage(caps, list(caps), D(80), allocation_mode="capacity_weighted", per_slot_floor=5)["sufficient"]
    assert not tb.coverage(caps, list(caps), D(80), allocation_mode="capacity_weighted", per_slot_floor=11)["sufficient"]
    legs = tb.capacity_weighted_legs(80, caps, per_slot_floor=5)
    assert legs == {"large": D(72), "small": D(8)}
    assert tb.capacity_weighted_legs(80, caps, per_slot_floor=10)["small"] == 10
    with pytest.raises(tb.TrancheError):
        tb.capacity_weighted_legs("100.01", caps, per_slot_floor=1)
    cfg = _decision("capacity.allocation_mode=capacity_weighted", f"tranches.count={count}")
    result = engine.build_plan(cfg)
    assert result["reduce_basket"]["allocation_mode"] == "capacity_weighted"
    for opt in result["bundle"]["options"]:
        if opt["selectable"] and opt["kind"] != "hold":
            assert sum(t["budget_pct"] for t in opt["tranches"]) == 100
    paired = tb.plan_paired_tranches(legs, {"target": 80}, tranche_count=count, min_leg=1)
    assert sum(t["budget_pct"] for t in paired["tranches"]) == 100
    assert tb.tranche_totals(paired["tranches"], "reduce_amounts") == legs


def test_measured_five_axes_are_bounded_and_drive_plan():
    cfg = _decision()
    option = cfg["strategy_ids"]["barbell"]
    before = engine.build_plan(cfg)["bundle"]["options"][-1]
    sample = cfg["decision_input"]["strategy_telemetry"][option]
    sample.update(short_gain=-2, long_gain=1000, risk_used=0, limits_covered=0, rollback_duration=1000)
    after = engine.build_plan(cfg)["bundle"]["options"][-1]
    assert [f["value"] for f in after["facets"]] == [0, 100, 100, 0, 0]
    assert all(f["basis"] == "measured" for f in after["facets"])
    assert after["computed"] != before["computed"]
    sample["risk_budget"] = 0
    with pytest.raises(engine.DecisionError):
        engine.build_plan(cfg)


@pytest.mark.parametrize("tree", ["docs", "skills"])
def test_entire_packaged_tree_is_identical(tree):
    def contents(root):
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    expected = contents(ROOT / tree)
    assert expected and contents(ROOT / "src" / "patchwork_os" / "resources" / tree) == expected


def test_domain_config_preserves_loopback_hosts():
    cfg = domain.load_config()
    assert set(cfg["allowed_hosts"]) == {"127.0.0.1", "localhost"}
    assert cfg["defaults"]["host"] == "127.0.0.1"


def test_wait_cursor_filters_and_cli_contract(tmp_path, capsys):
    config = ROOT / "config" / "domain_cmd.example.json"
    assert config.read_bytes() == (ROOT / "src/patchwork_os/resources/config" / config.name).read_bytes()
    ledger = HashChainLedger(tmp_path / "decisions.jsonl")
    choice = ledger.append({"kind": "strategy_choice", "seq": 1, "option_id": "a"})
    resolved = ledger.append({"kind": "strategy_resolved", "seq": 2, "option_id": "a"})
    assert domain.wait_for_new_decision(tmp_path, after_seq=0, once=True)["decision"] == choice
    assert domain.wait_for_new_decision(tmp_path, after_seq=1, once=True)["decision"] is None
    assert domain.wait_for_new_decision(tmp_path, after_seq=0, kind="resolved", once=True)["decision"] == resolved
    base = ["wait-decision", "--store-root", str(tmp_path), "--once"]
    assert cli.main(base) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "timeout"
    assert cli.main([*base, "--after-seq", "1", "--kind", "any"]) == 0
    assert json.loads(capsys.readouterr().out)["decision"] == resolved
    overlay = tmp_path / "overlay.json"
    overlay.write_text(json.dumps({"wait_decision": {"after_seq": 0, "kind": "resolved"}}), encoding="utf-8")
    assert cli.main([*base, "--config-json", str(config), "--input-json", str(overlay),
                     "--set", "wait_decision.kind=choice"]) == 0
    assert json.loads(capsys.readouterr().out)["decision"] == choice
    assert cli.main([*base, "--set", "kind=other"]) == 2
    assert "LOCKED_KEY_OVERRIDE_REFUSED" in capsys.readouterr().err
    assert cli.main([*base, "--after-seq", "-1"]) == 2
    assert not (tmp_path / ".patchwork").exists()


@pytest.mark.parametrize("options", [
    {"after_seq": True}, {"after_seq": -1}, {"after_seq": "all"}, {"kind": "missing"},
    {"timeout": -1}, {"timeout": float("nan")}, {"poll_seconds": 0}, {"poll_seconds": float("inf")},
])
def test_wait_rejects_invalid_arguments(tmp_path, options):
    with pytest.raises(domain.DomainStoreError):
        domain.wait_for_new_decision(tmp_path, once=True, **options)


def test_wait_auto_observes_only_fresh_appends(tmp_path, monkeypatch):
    ledger = HashChainLedger(tmp_path / "decisions.jsonl")
    ledger.append({"kind": "strategy_choice", "seq": 1})
    first_scan = threading.Event()
    rows = HashChainLedger.rows

    def observed_read(self, **kwargs):
        result = rows(self, **kwargs)
        first_scan.set()
        return result

    monkeypatch.setattr(HashChainLedger, "rows", observed_read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(domain.wait_for_new_decision, tmp_path, poll_seconds=0.01, timeout=3)
        assert first_scan.wait(2)
        choice = ledger.append({"kind": "quarry_choice", "seq": 2})
        assert pending.result(timeout=4)["decision"] == choice
    assert domain.wait_for_new_decision(tmp_path, timeout=0.01)["status"] == "timeout"


@pytest.mark.parametrize("damage", ["digest", "tail", "sequence"])
def test_wait_refuses_entire_corrupt_chain_without_repair(tmp_path, damage):
    ledger = HashChainLedger(tmp_path / "decisions.jsonl")
    ledger.append({"kind": "strategy_choice", "seq": 1})
    ledger.append({"kind": "strategy_resolved", "seq": 1 if damage == "sequence" else 2})
    raw = ledger.path.read_bytes()
    if damage == "digest":
        raw = raw.replace(b'"seq":2', b'"seq":3')
    elif damage == "tail":
        raw = raw[:-1]
    ledger.path.write_bytes(raw)
    with pytest.raises((domain.DomainStoreError, LedgerError)):
        domain.wait_for_new_decision(tmp_path, after_seq=0, once=True)
    assert cli.main(["wait-decision", "--store-root", str(tmp_path), "--after-seq", "0", "--once"]) == 2
    assert ledger.path.read_bytes() == raw


def _rejection_roundtrip(address, path, size, expected, extra=""):
    host, port = address
    header = (f"POST {path} HTTP/1.1\r\nHost: {host}:{port}\r\nContent-Length: {size}\r\n"
              f"{extra}Connection: close\r\n\r\n").encode()
    with socket.create_connection(address, timeout=5) as client:
        client.sendall(header + b"x" * size)
        result = bytearray()
        while data := client.recv(65536):
            result.extend(data)
    assert result.startswith(b"HTTP/1.") and result.split()[1] == str(expected).encode()


def test_early_rejection_drains_until_eof_on_both_http_servers(tmp_path, monkeypatch):
    cfg = cockpit.load_config(ROOT / "config/cockpit_v2.example.json")
    runtime = cockpit.CockpitRuntime(cfg, tmp_path / "cockpit")
    server, thread = cockpit.start_server(runtime, cfg["server"]["host"], 0)
    try:
        _rejection_roundtrip(server.server_address, "/api/surface", cfg["server"]["max_body_bytes"], 403)
        _rejection_roundtrip(server.server_address, "/api/surface", 2**21, 413)
    finally:
        server.stop()
        thread.join(timeout=5)

    web_root = tmp_path / "web"
    cli.initialize_workspace(web_root)
    ready = threading.Event()
    servers = []

    class TestServer(web.ThreadingHTTPServer):
        def serve_forever(self):
            servers.append(self)
            ready.set()
            super().serve_forever()

    monkeypatch.setattr(web, "ThreadingHTTPServer", TestServer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(web.serve, web_root, 0)
        assert ready.wait(5)
        try:
            _rejection_roundtrip(servers[0].server_address, "/api/input", 2**21, 403)
            token = web.LocalRuntimeBackend(web_root).owner["api_token"]
            _rejection_roundtrip(servers[0].server_address, "/api/input", 2**21, 400, f"X-PWOS-Token: {token}\r\n")
        finally:
            servers[0].shutdown()
            task.result(timeout=5)


def test_wait_refuses_rollback_and_noncanonical_bytes(tmp_path, monkeypatch):
    ledger = HashChainLedger(tmp_path / "decisions.jsonl")
    ledger.append({"kind": "strategy_choice", "seq": 1})
    raw = ledger.path.read_bytes()
    ledger.path.write_bytes(raw.replace(b'"seq":1', b'"seq":0,"seq":1'))
    with pytest.raises(LedgerError):
        domain.wait_for_new_decision(tmp_path, after_seq=0, once=True)
    ledger.path.write_bytes(raw)
    rows = HashChainLedger.rows

    def removing_read(self, **kwargs):
        snapshot = rows(self, **kwargs)
        self.path.unlink(missing_ok=True)
        return snapshot

    monkeypatch.setattr(HashChainLedger, "rows", removing_read)
    with pytest.raises(domain.DomainStoreError, match="DECISION_HISTORY_CHANGED"):
        domain.wait_for_new_decision(tmp_path, poll_seconds=0.01, timeout=1)


def test_wait_short_deadline_from_cli(tmp_path):
    assert cli.main(["wait-decision", "--store-root", str(tmp_path), "--timeout", "1e-5"]) == 3
    assert not list(tmp_path.iterdir())


def test_post_drain_budgets_and_malformed_header():
    from email.message import Message
    from types import SimpleNamespace

    config = ROOT / "config/cockpit_v2.example.json"
    for pair in ("max_bytes=false", "timeout_seconds=0", "timeout_seconds=-1"):
        with pytest.raises(ConfigRefusal, match="POST_DRAIN_INVALID"):
            cockpit.load_config(config, None, ["server.post_drain." + pair])
    headers = Message()
    headers["Content-Length"] = "9" * 5000
    with pytest.raises(cockpit.CockpitRefusal):
        cockpit.guard_size(headers, 8)
    left, right = socket.socketpair()
    with left, right, left.makefile("rb") as reader:
        right.sendall(b"abcdefgh")
        left.settimeout(1)
        handler = SimpleNamespace(headers=headers, connection=left, rfile=reader)
        web.drain_rejected_post(handler, (5, 1))
        assert handler.close_connection and left.gettimeout() == 1
        assert reader.read(3) == b"fgh"


def test_wait_idle_polls_recheck_metadata_before_reading_history(tmp_path, monkeypatch):
    class Clock:
        elapsed = 0

        def monotonic(self):
            return self.elapsed

        def sleep(self, seconds):
            self.elapsed += seconds

    ledger = HashChainLedger(tmp_path / "decisions.jsonl")
    ledger.append({"kind": "strategy_choice", "seq": 1})
    clock = Clock()
    scans = []
    read = HashChainLedger.rows

    def measured(self, **kwargs):
        scans.append(clock.monotonic())
        return read(self, **kwargs)

    monkeypatch.setattr(HashChainLedger, "rows", measured)
    monkeypatch.setattr(domain, "time", clock)
    result = domain.wait_for_new_decision(tmp_path, poll_seconds=1, timeout=4)
    assert result["status"] == "timeout" and scans == [0, 4]


def _skill_layout(tmp_path, targets):
    source = tmp_path / "skills/sample/SKILL.md"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"source\r\n")
    cfg = rm.load_config(ROOT / "config/resource_mirror.example.json", {
        "repo_root": str(tmp_path), "resources_dir": "packed", "roots": ["skills"],
        "required": ["skills"], "optional": [], "files": [],
    }, ["runtime_skill_mirrors=" + json.dumps({"family": targets})])
    return cfg, source


def test_runtime_mirror_copies_each_target_and_preserves_unmanaged_files(tmp_path):
    cfg, source = _skill_layout(tmp_path, ["primary", "secondary"])
    untouched = tmp_path / "secondary/custom/SKILL.md"
    untouched.parent.mkdir(parents=True)
    untouched.write_bytes(b"local")
    assert len(rm.mirror_sync(cfg, execute=False)["actions"]) == 3
    assert not (tmp_path / "primary").exists()
    assert rm.mirror_sync(cfg, execute=True)["after"]["in_sync"]
    for name in ("packed/skills", "primary", "secondary"):
        assert (tmp_path / name / "sample/SKILL.md").read_bytes() == source.read_bytes()
    secondary = tmp_path / "secondary/sample/SKILL.md"
    secondary.write_bytes(b"changed")
    assert len(rm.mirror_plan(cfg)["findings"]) == 1
    assert rm.mirror_sync(cfg, execute=True)["after"]["in_sync"]
    assert secondary.read_bytes() == source.read_bytes() and untouched.read_bytes() == b"local"
    assert not rm.mirror_sync(cfg, execute=False)["actions"]


def test_mirror_preserves_samefile_directory_and_file_aliases(tmp_path):
    cfg, source = _skill_layout(tmp_path, ["alias", "other"])
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / "skills", target_is_directory=True)
    file_alias = tmp_path / "other/sample/SKILL.md"
    file_alias.parent.mkdir(parents=True)
    os.link(source, file_alias)
    assert rm.mirror_sync(cfg, execute=True)["after"]["in_sync"]
    assert alias.is_symlink() and alias.samefile(tmp_path / "skills")
    assert file_alias.samefile(source) and source.read_bytes() == b"source\r\n"


@pytest.mark.parametrize("name", ["packed/skills", "secondary"])
def test_mirror_refuses_foreign_link_before_any_copy(tmp_path, name):
    cfg, source = _skill_layout(tmp_path, ["primary", "secondary"])
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    original = foreign / "SKILL.md"
    original.write_bytes(b"keep")
    link = tmp_path / name / "sample"
    link.parent.mkdir(parents=True)
    link.symlink_to(foreign, target_is_directory=True)
    with pytest.raises(ConfigRefusal, match="MIRROR_LINK_REFUSED"):
        rm.mirror_sync(cfg, execute=True)
    assert link.is_symlink() and original.read_bytes() == b"keep"
    assert source.read_bytes() == b"source\r\n" and not (tmp_path / "primary").exists()


@pytest.mark.parametrize("targets", ["one", [], [""], ["../other"], ["skills/nested"]])
def test_runtime_skill_mirror_refuses_invalid_roots(tmp_path, targets):
    with pytest.raises(ConfigRefusal, match="MIRROR_|LAYOUT_INVALID"):
        cfg, _ = _skill_layout(tmp_path, targets)
        rm.mirror_plan(cfg)


def test_machine_sync_audits_secondary_skill_root(tmp_path):
    _, source = _skill_layout(tmp_path, ["primary"])
    for name in ("primary", "secondary"):
        shutil.copytree(tmp_path / "skills", tmp_path / name)
    cfg = ms.load_config(ROOT / "config/machine_sync.example.json", {
        "repo_root": str(tmp_path), "surfaces": ["skills"],
        "runtime_targets": {"cc": {"skills": ["{repo_root}/primary", "{repo_root}/secondary"]}},
    })
    def check():
        return ms.probe(cfg)["surfaces"]["skills"]["runtimes"]["cc"]

    assert check()["ok"] is True
    (tmp_path / "secondary/sample/SKILL.md").write_bytes(b"drift")
    assert not check()["ok"] and check()["drifted"] == [source.parent.name]


def test_posix_hook_rendering_and_machine_sync_roundtrip(tmp_path):
    root = "/target/runtime tree/./unused/../repo"
    interpreter = "/tools/runtime env/bin/python3"
    files = hooks.render_kiro_hook_files(repo_root=root, interpreter_override=interpreter)
    for filename, doc in files.items():
        script = Path(filename).stem.replace("-", "_") + ".py"
        assert shlex.split(doc["hooks"][0]["action"]["command"]) == [
            interpreter, "-X", "utf8", "-B", "/target/runtime tree/repo/scripts/hooks/" + script, "--runtime", "kiro",
        ]
    shutil.copytree(ROOT / "config/machine_sync", tmp_path / "config/machine_sync")
    cfg = ms.load_config(ROOT / "config/machine_sync.example.json", {
        "repo_root": str(tmp_path), "surfaces": ["hooks"], "target_root": root,
        "interpreter_override": "python3",
    }, ["interpreter_override=" + interpreter])
    actions = ms.plan_sync(cfg)
    assert actions
    ms.apply_sync(actions, execute=True)
    for action in actions:
        projected = json.loads(action["target"].read_text(encoding="utf-8"))
        command = projected["hooks"]["PreToolUse"][0]["command"]
        assert shlex.split(command) == [interpreter, "-X", "utf8", "-B",
                                        "/target/runtime tree/repo/scripts/hooks/pre_tool_guard.py"]
    assert ms.probe(cfg)["parity_status"] == "in_sync"
    assert all(action["action"] == "unchanged" for action in ms.plan_sync(cfg))


@pytest.mark.parametrize("bad", [{"target_root": "relative"}, {"target_root": "//server/share"},
                                 {"interpreter_override": ""}, {"interpreter_override": "python -m"}])
def test_posix_projection_refuses_ambiguous_settings(bad):
    with pytest.raises((ms.SyncRefusal, ConfigRefusal)):
        ms.load_config(ROOT / "config/machine_sync.example.json", bad)


def test_runtime_mirror_updates_a_shared_root_once(tmp_path):
    cfg, source = _skill_layout(tmp_path, ["secondary", "primary"])
    primary, alias = tmp_path / "primary", tmp_path / "secondary"
    primary.mkdir()
    alias.symlink_to(primary, target_is_directory=True)
    actions = rm.mirror_sync(cfg, execute=True)["actions"]
    assert len(actions) == 2 and alias.is_symlink() and alias.samefile(primary)
    assert (alias / "sample/SKILL.md").read_bytes() == source.read_bytes()


@pytest.mark.parametrize("file_at", ["secondary", "secondary/sample"])
def test_mirror_rejects_obstructed_target_before_writing(tmp_path, file_at):
    cfg, _ = _skill_layout(tmp_path, ["primary", "secondary"])
    path = tmp_path / file_at
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"local")
    with pytest.raises(ConfigRefusal, match="MIRROR_TARGET_INVALID"):
        rm.mirror_sync(cfg, execute=True)
    assert not (tmp_path / "packed").exists() and path.read_bytes() == b"local"


@pytest.mark.parametrize("root", ["/", "/srv/..", "/target/../."])
def test_posix_target_refuses_normalized_filesystem_root(root):
    with pytest.raises(ValueError, match="POSIX_TARGET_ROOT_INVALID"):
        hooks.normalize_posix_target_root(root)


def test_posix_root_normalizes_without_replacing_legacy_interpreter():
    files = hooks.render_kiro_hook_files(repo_root="/target/temp/../tree", interpreter="python3")
    command = next(iter(files.values()))["hooks"][0]["action"]["command"]
    assert command.startswith("python3 -X utf8 -B /target/tree/scripts/hooks/")


def test_deploy_stamp_roundtrip_and_restart(tmp_path, monkeypatch):
    package = tmp_path / "package"
    for name in ("cockpit_contracts.py", "cockpit_v2_runtime.py", "assets/cockpit_v2.html"):
        target = package / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / "src" / "patchwork_os" / name).read_bytes())
    monkeypatch.setattr(cockpit, "package_files", lambda name: package)
    cfg = cockpit.load_config(COCKPIT_CONFIG)
    runtime = cockpit.CockpitRuntime(cfg, tmp_path)
    path = tmp_path / ".deploy-version.json"
    assert runtime.snapshot()["stamp_status"] == "missing"
    assert not path.exists()
    stamped = cockpit.stamp_deploy_version(tmp_path)
    assert stamped["deploy_stamp_ok"] and not stamped["restart_required"]
    assert json.loads(path.read_bytes())["revision"] == runtime.running_revision
    assert runtime.snapshot()["stamp_status"] == "ok"
    with (package / "assets/cockpit_v2.html").open("ab") as asset:
        asset.write(b"<!-- revision -->")
    next_revision = cockpit.stamp_deploy_version(tmp_path)["deployed_revision"]
    before = path.read_bytes()
    changed = runtime.snapshot()
    assert changed["stamp_status"] == "mismatch"
    assert changed["restart_required"] and not changed["deploy_stamp_ok"]
    restarted = cockpit.CockpitRuntime(cfg, tmp_path)
    assert restarted.running_revision == next_revision
    assert restarted.snapshot()["deploy_stamp_ok"]
    assert cockpit.verify_deploy_stamp(tmp_path, next_revision)["deploy_stamp_ok"]
    with pytest.raises(cockpit.CockpitRefusal, match="DEPLOY_REVISION_INVALID"):
        cockpit.stamp_deploy_version(tmp_path, "")
    assert path.read_bytes() == before


def test_deploy_stamp_refuses_linked_file(tmp_path):
    external = tmp_path / "existing"
    external.write_bytes(b'{"schema_version":1,"revision":"abcdef0"}')
    link = tmp_path / ".deploy-version.json"
    try:
        link.symlink_to(external)
    except OSError:
        pytest.skip("symlink creation unavailable")
    assert cockpit.verify_deploy_stamp(tmp_path, "abcdef0")["stamp_status"] == "invalid"
    with pytest.raises(ValueError, match="STATE_PATH_LINKED"):
        cockpit.stamp_deploy_version(tmp_path, "abcd123")
    assert link.is_symlink() and external.read_bytes() == b'{"schema_version":1,"revision":"abcdef0"}'


@pytest.mark.parametrize("raw", [b"{", b"[]", b'{"schema_version":true,"revision":"abcdef0"}',
                                 b'{"schema_version":1,"revision":"abcdef0","revision":"abcdef0"}'])
def test_deploy_stamp_rejects_malformed_or_ambiguous_data(tmp_path, raw):
    stamp = tmp_path / ".deploy-version.json"
    stamp.write_bytes(raw)
    result = cockpit.verify_deploy_stamp(tmp_path, "abcdef0")
    assert not result["deploy_stamp_ok"] and result["stamp_status"] == "invalid"
    assert not result["restart_required"]
    assert stamp.read_bytes() == raw


@pytest.mark.parametrize("bad", [0, -1, 1.25, True, None])
def test_launch_capacity_rejects_invalid_limits(bad):
    with pytest.raises(cockpit.CockpitRefusal, match="LAUNCH_CAPACITY_INVALID"):
        cockpit.load_config(COCKPIT_CONFIG, {"launch_capacity": {"max_sessions": bad}})
    with pytest.raises(contracts.ContractRefusal, match="LAUNCH_CAPACITY_INVALID"):
        contracts.launch_capacity(max_sessions=bad, live_sessions=0)


def test_live_launch_capacity_tracks_expiry_and_end_over_http_and_sse(tmp_path):
    cfg = cockpit.load_config(COCKPIT_CONFIG, {"launch_capacity": {"max_sessions": 3}},
                              ["launch_capacity.max_sessions=1"])
    now = 100
    runtime = cockpit.CockpitRuntime(cfg, tmp_path, clock=lambda: now)
    assert runtime.snapshot()["launch_capacity"] == {
        "max_sessions": 1, "live_sessions": 0, "available_slots": 1, "can_launch": True,
    }
    server, _ = cockpit.start_server(runtime, cfg["server"]["host"], 0)
    try:
        def fetch(route):
            headers = {"Authorization": "Bearer " + runtime.auth.token_path.read_text().strip()}
            code, _, raw = cockpit._request(server.server_port, "GET", route, headers=headers)
            assert code == 200
            return raw

        runtime.bus.register_session("one", ttl_seconds=5)
        runtime.bus.register_session("two")
        at_limit = json.loads(fetch("/api/state"))["launch_capacity"]
        assert at_limit == {"max_sessions": 1, "live_sessions": 2, "available_slots": 0, "can_launch": False}
        now += 6
        cockpit.stamp_deploy_version(tmp_path)
        frame = fetch("/api/stream/events?once=1").split(b"data: ", 1)[1].splitlines()[0]
        current = json.loads(frame)
        assert current["deploy_stamp_ok"] and current["launch_capacity"]["live_sessions"] == 1
        assert not current["launch_capacity"]["can_launch"]
        runtime.bus.end_session("two")
        assert json.loads(fetch("/api/state"))["launch_capacity"]["available_slots"] == 1
    finally:
        server.stop()


def test_existing_guard_accepts_resolved_rules_and_funded_legs():
    cfg = _decision()
    args = (D(0), ["source"], ["low", "high"], {"source": 1, "low": 1, "high": 1.6}, cfg["risk_expansion_guard"])
    assert engine.risk_expansion_blocked("NORMAL", *args) is None
    assert engine.risk_expansion_blocked("STRESS", *args, allocate_amounts={"low": 1, "high": 9})


def test_exposure_measurement_in_bundle_tracks_final_amounts():
    cfg = _decision("capacity.allocation_mode=capacity_weighted")
    bundle = engine.build_plan(cfg)["bundle"]
    option = bundle["options"][-1]
    assert option["selectable"]
    guard = option["exposure_guard"]
    assert guard["ok"] and guard["weighted_delta"] != guard["simple_delta"]
    assert guard["ceiling"] == D("0.35")
    cfg["risk_expansion_guard"]["applies_to"] = []
    with pytest.raises(engine.DecisionError):
        engine.build_plan(cfg)


def test_delta_is_bound_to_unchanged_proposal_and_cannot_replay_past_stop(proposal):
    cfg, store, bundle = proposal
    first = _delta(cfg, bundle, 2)
    store.record_pre_step_delta(first)
    stop = store.record_pre_step_delta(_delta(cfg, bundle, 2, ["pause"]))
    assert store.record_pre_step_delta(_delta(cfg, bundle, 2, ["pause"])) == stop
    with pytest.raises(engine.DecisionError, match="DELTA_STALE"):
        store.record_pre_step_delta(first)
    bundle["options"][0]["computed"]["score"] = 100
    with pytest.raises(engine.DecisionError, match="PROPOSAL_CHANGED"):
        store.propose(bundle)


def test_cli_record_delta_and_timeout_roundtrip(proposal, tmp_path, capsys):
    _, store, bundle = proposal
    base = ["decision-cmd", "--config-json", str(DECISION_CONFIG), "--set", f"ledger.dir={tmp_path.as_posix()}",
            "--set", f"decision_input.bundle_id={bundle['bundle_id']}", "--set", f"decision_input.window_utc={WINDOW}",
            "--set", "require_pre_step_delta=true"]
    assert cli.main([*base, "record-delta", "--set", "decision_input.proposed_deltas=[-18]",
                     "--set", "decision_input.hard_stop_reasons=[]", "--set", f"decision_input.observed_utc={OBSERVED}"]) == 0
    row = json.loads(capsys.readouterr().out)["row"]
    assert store.deltas.rows(strict=True) == [row]
    follow = [*base, "--set", "decision_input.delta_record=" + json.dumps(row)]
    assert cli.main([*follow, "plan"]) == 2
    assert "OPERATOR_CHOICE_REQUIRED" in capsys.readouterr().err
    for cmd in ("resolve-deadline", "plan"):
        assert cli.main([*follow, cmd, "--set", f"decision_input.pulse.now={DEADLINE}"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out.get("pre_step_gate", out)["status"] == "TIMEOUT_FALLBACK_HIGHEST_ROI"
    assert not store.decisions.rows()


def test_weighted_search_and_rounding_never_lose_a_cent():
    caps = {"a": D(1), "b": D("19.019"), "c": D("10.009")}
    basket = tb.search_capacity_basket(list(caps), caps, [D("29.01")], basket_limit=2, per_slot_floor=1)
    assert basket["selected"] == ["b", "c"]
    assert not tb.coverage(caps, ["b", "c"], D("29.02"), allocation_mode="capacity_weighted")["sufficient"]
    for amount in range(3, 101):
        total = D(amount) / 100
        legs = tb.capacity_weighted_legs(total, caps, per_slot_floor="0.01")
        assert min(legs.values()) >= D("0.01") and sum(legs.values()) == total
        assert all(legs[k] <= caps[k] and legs[k] == legs[k].quantize(D("0.01")) for k in caps)


def test_inconsistent_guard_or_axis_data_fails_closed():
    with pytest.raises(engine.DecisionError):
        engine.build_plan(_decision("risk_expansion_guard.max_normal_exposure_delta=0.2"))
    cfg = _decision()
    cfg["radar_axes"][0]["weight"] = -1
    with pytest.raises(engine.DecisionError):
        engine.build_plan(cfg)


@pytest.mark.parametrize("status", ["dismissed", "superseded", "consumed"])
@pytest.mark.parametrize("change", [2, 16])
def test_closed_choices_never_reopen_at_the_gate(proposal, status, change):
    cfg, store, bundle = proposal
    cfg["require_pre_step_delta"] = True
    row = store.record_pre_step_delta(_delta(cfg, bundle, change))
    store.decisions._clock = lambda: datetime.fromisoformat(OBSERVED)
    choice = store.select({**bundle, "option_id": bundle["comparison_option_id"]}, max_note_chars=10)
    store.resolve({"bundle_id": bundle["bundle_id"], "status": status, "if_match": choice["sha256"]})
    with pytest.raises(engine.DecisionError, match="ALREADY_RESOLVED"):
        engine.validate_execution_gate(cfg, bundle["bundle_id"], store=store, delta_record=row,
                                       window_utc=WINDOW, now_utc=DEADLINE)


def test_required_gate_uses_current_policy_and_verifies_whole_chain(proposal):
    cfg, store, bundle = proposal
    cfg["require_pre_step_delta"] = True
    row = store.record_pre_step_delta(_delta(cfg, bundle, 12))
    cfg["incremental_auto_apply_delta_pct"] = 10
    with pytest.raises(engine.DecisionError, match="DELTA_LEDGER_MISMATCH"):
        _resolve(proposal, row)
    cfg["incremental_auto_apply_delta_pct"] = 15
    with store.decisions.path.open("ab") as file:
        file.write(b'{"kind":')
    with pytest.raises(LedgerError, match="LEDGER_TORN_TAIL"):
        _resolve(proposal, row)


def test_validator_compares_both_paired_amount_representations():
    cfg = _decision()
    bundle = json.loads(json.dumps(engine.jsonable(engine.build_plan(cfg)["bundle"])))
    amounts = bundle["options"][-1]["plan"]["tranches"][0]["allocate_amounts"]
    items = [item for item in amounts if item not in cfg["buffer_assets"]]
    amounts[items[0]], amounts[items[1]] = "0.05", "1.95"
    with pytest.raises(engine.DecisionError, match="TRANCHES_MISMATCH"):
        engine.validate_bundle(bundle, cfg)


def test_verify_matches_strict_decision_consumers(proposal):
    _, store, _ = proposal
    path = store.proposals.path
    path.write_bytes(path.read_bytes().replace(b'"revision":1', b'"revision":0,"revision":1'))
    assert not store.verify()["proposals"]["ok"]


def test_posix_projection_handles_foreign_relative_separators_and_refuses_escape():
    command = hooks.project_posix_hook_command(
        r"python -B scripts\hooks\item.py", target_root="/target/root", interpreter_override="python3")
    assert shlex.split(command) == ["python3", "-B", "/target/root/scripts/hooks/item.py"]
    for source in ("/foreign/script.py", "../elsewhere.py", r"..\other.py"):
        with pytest.raises(ValueError):
            hooks.project_posix_hook_command("python " + source, target_root="/target/root")


def test_capacity_weighted_solves_each_target_under_slot_and_group_limits():
    cfg = _decision("capacity.allocation_mode=capacity_weighted", "capacity.per_slot_floor=9")
    bundle = engine.build_plan(cfg)["bundle"]
    for index, target in [(1, 30), (3, 30), (4, 60)]:
        option = bundle["options"][index]
        assert option["selectable"], option["blocked_reason"]
        amounts = tb.tranche_totals(option["tranches"], "reduce_amounts")
        assert sum(amounts.values()) == target and min(amounts.values()) >= 9
        assert max(option["final_check"]["group_share_pct"].values()) <= 50


def test_bare_skill_destinations_use_configured_repo(tmp_path):
    cfg, _ = _skill_layout(tmp_path, ["primary", "secondary"])
    rm.mirror_sync(cfg, execute=True)
    sync = ms.load_config(ROOT / "config/machine_sync.example.json", {
        "repo_root": str(tmp_path), "surfaces": ["skills"],
        "runtime_targets": {"cc": {"skills": ["primary", "secondary"]}},
    })
    assert ms.probe(sync)["surfaces"]["skills"]["runtimes"]["cc"]["ok"]


def test_step_budgets_cannot_offset_negative_values():
    plan = tb.plan_paired_tranches({"from_item": 10}, {"to_item": 10}, tranche_count=2, min_leg=1)
    plan["tranches"][0]["budget_pct"] = -100
    plan["tranches"][1]["budget_pct"] = 200
    with pytest.raises(tb.TrancheError, match="BUDGET"):
        tb.validate_paired_plan(plan)


def test_explicit_deployment_can_converge_on_restart(tmp_path):
    cockpit.stamp_deploy_version(tmp_path, "abc1234")
    cfg = cockpit.load_config(COCKPIT_CONFIG, {"running_revision": "abc1234"})
    assert cockpit.CockpitRuntime(cfg, tmp_path).snapshot()["deploy_stamp_ok"]
    with pytest.raises(cockpit.CockpitRefusal, match="DEPLOY_REVISION_INVALID"):
        cockpit.load_config(COCKPIT_CONFIG, {"running_revision": "invalid"})


def test_deploy_fingerprint_includes_handler_dependency(tmp_path, monkeypatch):
    package = tmp_path / "package"
    (package / "assets").mkdir(parents=True)
    for name in ("cockpit_contracts.py", "cockpit_v2_runtime.py", "assets/cockpit_v2.html", "web.py"):
        (package / name).write_bytes(b"before")
    monkeypatch.setattr(cockpit, "package_files", lambda name: package)
    first = cockpit.stamp_deploy_version(tmp_path)["deployed_revision"]
    (package / "web.py").write_bytes(b"after")
    cockpit.stamp_deploy_version(tmp_path)
    assert cockpit.verify_deploy_stamp(tmp_path, first)["restart_required"]


def test_malformed_telemetry_is_a_structured_cli_refusal(capsys):
    cfg = _decision()
    key = cfg["strategy_ids"]["hold"]
    assert engine.main(["--config-json", str(DECISION_CONFIG), "--set",
                        f"decision_input.strategy_telemetry.{key}=null", "plan"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "TELEMETRY_INVALID"


def test_supersession_audit_persists_without_loosening_current_session(proposal):
    cfg, store, _ = proposal
    pulse = cfg["decision_input"]["pulse"]
    pulse.update(session_id="cycle", pre_window_alert=True, close_alerts=[], close_confirmed=False,
                 close_positive=True, guard_gaps_pct=dict.fromkeys(pulse["guard_gaps_pct"], 0), supplied_floor_pct=[])
    rules = cfg["pulse"]
    store.record_pulse("cycle", engine.evaluate_pulse(pulse, rules), engine.sha256_doc(rules))
    pulse["close_confirmed"] = True
    current = engine.evaluate_pulse(pulse, rules, session_state=store.session_state("cycle"))
    assert current["computed_reserve_pct"] == 0 and current["reserve_pct"] == 50
    store.record_pulse("cycle", current, engine.sha256_doc(rules))
    assert store.pulses.rows(strict=True)[-1]["superseded_pre_window_alert"] is True


def test_exposure_policy_bounds_cover_both_entry_points_and_parent_replacements():
    cfg = _decision("risk_expansion_guard.max_normal_exposure_delta=100")
    with pytest.raises(engine.DecisionError, match="POLICY_OUT_OF_BOUNDS"):
        engine.risk_expansion_blocked("NORMAL", 0, ["from_item"], ["to_item"],
                                      {"from_item": 1, "to_item": 4}, cfg["risk_expansion_guard"])
    with pytest.raises(ConfigRefusal, match="LOCKED_KEY_OVERRIDE_REFUSED"):
        _decision("risk_expansion_guard.bounds.max_normal_exposure_delta=[0,100]")
    with pytest.raises(ConfigRefusal, match="LOCKED_KEY_OVERRIDE_REFUSED"):
        _decision(risk_expansion_guard={"bounds": {}})
    with pytest.raises(ConfigRefusal, match="LOCKED_KEY_OVERRIDE_REFUSED"):
        _decision("risk_expansion_guard=null")
    cfg = _decision("risk_expansion_guard.max_normal_exposure_delta=0.8")
    assert cfg["risk_expansion_guard"]["max_normal_exposure_delta"] == 0.8


@pytest.mark.parametrize("executable", [r"env\Scripts\python.exe", r'"runtime env\Scripts\python.exe"'])
def test_interpreter_override_recognizes_foreign_executable(executable):
    script = hooks.project_posix_hook_command(executable + r" -B scripts\hooks\item.py",
                                               interpreter_override="python3", target_root="/deployment")
    assert shlex.split(script) == ["python3", "-B", "/deployment/scripts/hooks/item.py"]
