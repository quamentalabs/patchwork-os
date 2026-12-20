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
