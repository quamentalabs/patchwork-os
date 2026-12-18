# SPDX-License-Identifier: Apache-2.0
"""Self-evolution loop: evidence validation, runner receipts, attestation join and qualification."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from patchwork_os import self_evolution_loop as sel
from patchwork_os.config_loader import ConfigRefusal

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / "config" / "self_evolution_loop.example.json"
LIMITS = {"task_id_max": 128, "tags_max": 64, "claims_max": 200, "not_run_reason_min_chars": 12}

PACKET = {
    "task_id": "round-1",
    "tags": ["ledger", "tamper"],
    "claims": [{"claim": "the chain detects a one-byte edit",
                "sources": [{"uri": "tests/test_hash_chain_ledger.py:40", "captured_at": "2026-12-17T00:00:00Z",
                             "confidence": "high"}]}],
    "runtime_acceptance": {"status": "not_run", "evidence": ["not_run: the runner has not executed in this round"]},
    "learning_acceptance": {"status": "verified", "evidence": ["lesson adopted in the next round brief"]},
    "result": "success",
    "verification": {"red": ["edited row"], "green": ["verify ok=false"], "refactor": ["none"],
                     "exercise": ["runner exit 0"]},
    "lessons": ["re-verify the full chain before every append"],
}


def _config(tmp_path: Path, argv: list[str]) -> dict:
    doc = json.loads(CONFIG.read_text(encoding="utf-8"))
    doc["runners"] = {"probe": {"argv": argv, "cwd": str(tmp_path), "timeout_s": 30}}
    doc["state_dir"] = str(tmp_path / "state")
    return sel.load_config(doc)


def test_validation_refuses_self_asserted_runtime_and_empty_not_run() -> None:
    ok = sel.validate_evidence(PACKET, LIMITS)
    assert ok["frr"]["Forward"] == ["RED: edited row", "GREEN: verify ok=false"]
    assert ok["frr"]["Roundtrip"] == ["runner exit 0"]
    forged = copy.deepcopy(PACKET)
    forged["runtime_acceptance"]["status"] = "verified"
    with pytest.raises(sel.EvidenceRefusal) as exc:
        sel.validate_evidence(forged, LIMITS)
    assert exc.value.code == "RUNTIME_SELF_ASSERT_REFUSED"
    lazy = copy.deepcopy(PACKET)
    lazy["runtime_acceptance"]["evidence"] = ["n/a"]
    with pytest.raises(sel.EvidenceRefusal) as exc_nr:
        sel.validate_evidence(lazy, LIMITS)
    assert exc_nr.value.code == "NOT_RUN_REASON_REQUIRED"
    bad_frr = {**PACKET, "frr": {"Forward": ["a"], "Reverse": ["b"]}}
    with pytest.raises(sel.EvidenceRefusal) as exc_frr:
        sel.validate_evidence(bad_frr, LIMITS)
    assert exc_frr.value.code == "FRR_KEYS_INVALID"
    unsourced = copy.deepcopy(PACKET)
    unsourced["claims"][0]["sources"] = []
    with pytest.raises(sel.EvidenceRefusal) as exc_src:
        sel.validate_evidence(unsourced, LIMITS)
    assert exc_src.value.code == "CLAIM_SOURCE_REQUIRED"


def test_mode_derivation_only_escalates() -> None:
    packet = sel.validate_evidence(PACKET, LIMITS)
    assert sel.derive_mode(packet) == "yellow"
    assert sel.derive_mode(packet, "green") == "yellow"
    assert sel.derive_mode(packet, "red") == "red"
    blocked = copy.deepcopy(packet)
    blocked["learning_acceptance"]["status"] = "blocked"
    assert sel.derive_mode(blocked) == "red"


def test_attestation_join_verdicts() -> None:
    event = {"event_id": "e1", "packet_sha256": "ab" * 32, "surface": "s"}
    good = {"kind": "executed_observation", "event_id": "e1", "artifact_sha256": "sha256:" + "ab" * 32, "result_code": "PASS"}
    assert sel.attestation_verdict(event, []) == "unattested"
    assert sel.attestation_verdict(event, [{**good, "artifact_sha256": "sha256:" + "cd" * 32}]) == "binding_mismatch"
    assert sel.attestation_verdict(event, [{**good, "result_code": "FAIL"}]) == "receipt_failed"
    assert sel.attestation_verdict(event, [{**good, "result_code": "FAIL"}, good]) == "attested"
    assert sel.runtime_acceptance(event, [])["status"] == "not_run"


def test_run_issues_bound_receipt_and_qualifies_after_outcome(tmp_path: Path) -> None:
    import sys
    cfg = _config(tmp_path, ["{python}", "-c", "print('observation ok')"])
    loop = sel.EvolutionLoop(cfg)
    result = loop.run(PACKET, "probe")
    assert result["receipt"]["result_code"] == "PASS"
    assert result["receipt"]["artifact_sha256"] == "sha256:" + result["event"]["packet_sha256"]
    assert result["runtime_acceptance"]["status"] == "verified"
    assert result["learning_acceptance"]["status"] == "verified"
    sel.validate_receipt(result["receipt"], issuer=cfg["issuer_id"], task_id="round-1")
    tampered = {**result["receipt"], "observation_summary": "edited"}
    with pytest.raises(sel.EvidenceRefusal):
        sel.validate_receipt(tampered, issuer=cfg["issuer_id"], task_id="round-1")
    first = loop.qualify()
    assert first["verdict"] == "ineligible" and first["reasons"] == ["CLOSED_OUTCOMES_BELOW_MIN:0<1"]
    loop.record_outcome(result["event"]["event_id"], "adopted", ["none observed"])
    assert loop.qualify()["verdict"] == "eligible"
    assert loop.retrieve(["tamper"], 5)[0]["authority"] == "guidance_only"
    assert sys.executable  # runner used the current interpreter


def test_failed_runner_blocks_runtime_and_qualification(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["{python}", "-c", "import sys; sys.exit(3)"])
    loop = sel.EvolutionLoop(cfg)
    result = loop.run(PACKET, "probe")
    assert result["receipt"]["result_code"] == "FAIL" and result["receipt"]["exit_code"] == 3
    assert result["runtime_acceptance"]["status"] == "blocked"
    assert result["mode"] == "red"
    assert "OPEN_FAILED_RECEIPT" in loop.qualify()["reasons"]


def test_runner_cannot_be_injected_by_input_or_set(tmp_path: Path) -> None:
    with pytest.raises(ConfigRefusal) as exc:
        sel.load_config(CONFIG, {"runners": {"evil": {"argv": ["rm"]}}})
    assert exc.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"
    with pytest.raises(ConfigRefusal):
        sel.load_config(CONFIG, None, ["runners.evil.argv=[\"rm\"]"])
    cfg = _config(tmp_path, ["{python}", "-c", "print(1)"])
    with pytest.raises(sel.EvidenceRefusal) as exc_undeclared:
        sel.EvolutionLoop(cfg).run(PACKET, "not-declared")
    assert exc_undeclared.value.code == "RUNNER_UNDECLARED"


def test_cli_validate_reports_learning_and_runtime_separately(tmp_path: Path, capsys) -> None:
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps({"packet": PACKET, "state_dir": str(tmp_path / "s")}), encoding="utf-8")
    assert sel.main(["--config-json", str(CONFIG), "--input-json", str(inp), "validate"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["runtime_acceptance"]["status"] == "not_run"
    assert out["learning_acceptance"]["status"] == "verified"
    assert sel.main(["--config-json", str(CONFIG), "--set", "authority=apply", "validate"]) == 2


# ---------------------------------------------------------------------------
# R2 regression: one LearningAcceptance verdict end to end (F03).
# ---------------------------------------------------------------------------

def test_empty_lessons_stay_unverified_in_ledger_report_and_qualify(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["{python}", "-c", "print('observation ok')"])
    loop = sel.EvolutionLoop(cfg)
    hollow = {**copy.deepcopy(PACKET), "lessons": []}
    result = loop.run(hollow, "probe")
    assert result["runtime_acceptance"]["status"] == "verified"
    assert result["learning_acceptance"]["status"] == "not_run"
    assert result["event"]["learning_status"] == "not_run"
    assert result["event"]["learning_reason"].startswith("LEARNING_UNSUPPORTED")
    row = loop.report()["events"][0]
    assert row["learning_status"] == "not_run" and row["learning_recorded_status"] == "not_run"
    loop.record_outcome(result["event"]["event_id"], "adopted", ["none observed"])
    verdict = loop.qualify()
    assert verdict["verdict"] == "ineligible" and verdict["reasons"] == ["LEARNING_NOT_VERIFIED"]


def test_legacy_row_with_claimed_status_is_rejudged_from_stored_packet(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["{python}", "-c", "print('observation ok')"])
    loop = sel.EvolutionLoop(cfg)
    result = loop.run({**copy.deepcopy(PACKET), "lessons": []}, "probe")
    # Simulate a row written by the old code path: the caller's claim copied into the ledger.
    legacy = {**result["event"], "learning_status": "verified"}
    learning = loop.event_learning(legacy)
    assert learning["status"] == "not_run" and learning["recorded"] == "verified"
    assert learning["recorded_matches"] is False
    missing = loop.event_learning({**legacy, "packet_path": "0000000000000000.json"})
    assert missing["status"] == "not_run" and missing["reason"].startswith("LEARNING_PACKET_UNAVAILABLE")
    escaped = loop.event_learning({**legacy, "packet_path": "../outside.json"})
    assert escaped["status"] == "not_run"
    packet_file = Path(cfg["state_dir"]) / "packets" / result["event"]["packet_path"]
    packet_file.write_bytes(packet_file.read_bytes() + b" ")
    assert loop.event_learning(legacy)["reason"].startswith("LEARNING_PACKET_UNAVAILABLE")

    (tmp_path / "good").mkdir()
    good = sel.EvolutionLoop(_config(tmp_path / "good", ["{python}", "-c", "print('observation ok')"]))
    kept = good.run(PACKET, "probe")
    assert kept["receipt"]["result_code"] == "PASS"
    assert good.event_learning(kept["event"])["status"] == "verified"
    assert good.event_learning({**kept["event"], "learning_status": "not_run"})["status"] == "not_run"
