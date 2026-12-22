# SPDX-License-Identifier: Apache-2.0
"""Contract and negative-control tests for cross-runtime mirror-parity pwos learn subsystem."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from patchwork_os import cli, learn_engine

REPO_ROOT = Path(__file__).resolve().parents[1]
CFG_PATH = REPO_ROOT / "config" / "learn_engine.example.json"


def test_learn_propose_and_approval_gate(tmp_path: Path, capsys) -> None:
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps({
        "proposal_id": "wave2-test",
        "candidates": [{
            "id": "c1",
            "kind": "skill",
            "target_path": "skills/pwos-demo/SKILL.md",
            "summary": "Bounded demo skill.",
            "evidence_ids": ["ev-1"],
            "content": "---\nname: pwos-demo\ndescription: Demo\n---\n# Demo\n",
        }],
    }), encoding="utf-8")
    rc = cli.main(["learn", "--config-json", str(CFG_PATH), "--input-json", str(inp), "propose"])
    assert rc == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["status"] == "ready_for_approval"
    assert rec["mutations_performed"] is False
    prop_file = tmp_path / "proposal.json"
    prop_file.write_text(json.dumps(rec), encoding="utf-8")

    # Missing approval refused
    rc_no = cli.main(["learn", "--config-json", str(CFG_PATH), "verify-approval", "--proposal", str(prop_file)])
    assert rc_no == 2
    assert json.loads(capsys.readouterr().err)["code"] == "APPROVAL_RECEIPT_REQUIRED"

    # Valid approval succeeds
    appr_file = tmp_path / "appr.json"
    appr_file.write_text(json.dumps({
        "approved": True,
        "approved_by": "operator",
        "proposal_sha256": rec["proposal_sha256"],
    }), encoding="utf-8")
    rc_ok = cli.main([
        "learn", "--config-json", str(CFG_PATH),
        "verify-approval", "--proposal", str(prop_file), "--approval", str(appr_file),
    ])
    assert rc_ok == 0
    assert json.loads(capsys.readouterr().out)["apply_authorized"] is True


@pytest.mark.parametrize("cand,code", [
    ({"id": "c1", "kind": "rule", "evidence_ids": ["e1"], "content": "x" * 19000}, "PROJECTION_OVER_BUDGET"),
    ({"id": "c2", "kind": "skill", "evidence_ids": ["e2"], "content": "y" * 17000}, "SKILL_OVER_BUDGET"),
    ({"id": "c3", "kind": "skill", "evidence_ids": ["e3"], "frontmatter": {"disable-model-invocation": True}, "content": "ok"}, "FRONTMATTER_VANISH_HAZARD"),
    ({"id": "c4", "kind": "pattern_doc", "target_path": "docs/MEMORY.md", "evidence_ids": ["e4"], "content": "ok"}, "INDEX_DIRECT_EDIT_FORBIDDEN"),
    ({"id": "c5", "kind": "pattern_doc", "evidence_ids": ["e5"], "content": "Use runtime-private customization manual."}, "RUNTIME_SPECIFIC_SSOT_FORBIDDEN"),
    ({"id": "c6", "kind": "pattern_doc", "evidence_ids": [], "content": "no ev"}, "EVIDENCE_ID_REQUIRED"),
])
def test_learn_negative_controls(cand: dict, code: str) -> None:
    cfg = learn_engine.load_config(CFG_PATH, {"proposal_id": "neg", "candidates": [cand]})
    rec = learn_engine.evaluate_proposal(cfg)
    assert rec["status"] == "refused"
    assert code in {v["code"] for v in rec["violations"]}


def test_learn_propose_with_pattern_extract_feedforward_and_level_up_triage(tmp_path: Path, capsys) -> None:
    db_file = tmp_path / "loop_patterns.sqlite"
    samples = [
        {"runtime": "cc", "session_id": f"s{i}", "observed_utc": f"2026-12-2{i % 2}T0{i}:00:00Z", "text": "drift stale retry timeout" if i % 2 == 0 else "verified green pass"}
        for i in range(8)
    ]
    pe_payload = {
        "samples": samples,
        "set_pairs": [f"extractor.db_path={db_file.as_posix()}"],
    }
    inp = tmp_path / "loop_in.json"
    inp.write_text(json.dumps({
        "proposal_id": "closed-loop-1",
        "pattern_extract_input": pe_payload,
        "candidates": [{
            "id": "c-loop",
            "kind": "config_gate",
            "target_path": "config/gates.json",
            "summary": "Bind extracted drift features into deterministic gate.",
            "evidence_ids": ["ev-loop-1"],
            "content": "{\"gate\": \"verified\"}\n",
        }],
    }), encoding="utf-8")
    rc = cli.main(["learn", "--config-json", str(CFG_PATH), "--input-json", str(inp), "propose"])
    assert rc == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["status"] == "ready_for_approval"
    ff = rec["pattern_extract_feedforward"]
    assert ff is not None
    assert ff["domain"] == "runtime_logs"
    assert ff["total_items"] == 8
    assert ff["feedforward_sha256"].startswith("sha256:")

    lu_in = tmp_path / "level_up.json"
    lu_in.write_text(json.dumps({
        "pattern_extract_input": pe_payload,
        "level_up_items": [
            {"id": "lu-1", "disposition": "eliminate", "target_surface": "stale_workflows", "rationale": "Retire legacy workflow copies", "evidence_ids": ["ev-1"], "long_term_roi_rank": 1},
            {"id": "lu-2", "disposition": "automate", "target_surface": "catalog_refresh", "rationale": "Automate catalog diff guard", "evidence_ids": ["ev-2"], "long_term_roi_rank": 2},
            {"id": "lu-3", "disposition": "delegate", "target_surface": "cross_family_review", "rationale": "Route audit to distinct family", "evidence_ids": ["ev-3"], "long_term_roi_rank": 3},
        ],
    }), encoding="utf-8")
    rc_lu = cli.main(["learn", "--config-json", str(CFG_PATH), "--input-json", str(lu_in), "level-up"])
    assert rc_lu == 0
    lu_rec = json.loads(capsys.readouterr().out)
    assert lu_rec["status"] == "ready_for_approval"
    assert lu_rec["level_up_sha256"].startswith("sha256:")
    assert [c["disposition"] for c in lu_rec["candidates"]] == ["eliminate", "automate", "delegate"]
    assert lu_rec["pattern_extract_feedforward"]["ingest_delta"]["skipped_unchanged"] == 8

    # Negative control: > 3 candidates triggers LEVEL_UP_OVER_CAP
    over_cfg = learn_engine.load_config(CFG_PATH, {
        "level_up_items": [
            {"id": f"x-{i}", "disposition": "defer", "target_surface": "s", "rationale": "r", "evidence_ids": ["e"]}
            for i in range(4)
        ]
    })
    over_rec = learn_engine.evaluate_level_up(over_cfg)
    assert over_rec["status"] == "refused"
    assert "LEVEL_UP_OVER_CAP" in {v["code"] for v in over_rec["violations"]}
