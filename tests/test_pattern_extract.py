# SPDX-License-Identifier: Apache-2.0
"""Tests for pwos pattern-extract: 5-runtime continuity, CLI guard, and incremental frozen-centroid extraction."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from patchwork_os import cli, pattern_extract as pe

REPO_ROOT = Path(__file__).resolve().parents[1]
CFG = REPO_ROOT / "config" / "pattern_extract.example.json"


def test_continuity_elevates_budget_on_compact_epoch(tmp_path: Path) -> None:
    inp0 = tmp_path / "c0.json"
    inp0.write_text(json.dumps({
        "session_state": {
            "runtime": "agy",
            "compact_epoch": 0,
            "active_plan": "plan.json",
            "last_completed": "A" * 400,
            "recent_commits": ["abc1234 feat: base"],
        }
    }), encoding="utf-8")
    r0 = pe.evaluate_continuity(pe.load_config(CFG, inp0))
    assert r0["ok"] is True
    assert r0["elevated_budget"] is False
    assert r0["budget_chars"] == 300
    assert len(r0["summary"]) <= 300

    inp1 = tmp_path / "c1.json"
    inp1.write_text(json.dumps({
        "session_state": {
            "runtime": "codex",
            "compact_epoch": 3,
            "active_plan": "plan.json",
            "last_completed": "B" * 400,
            "recent_commits": ["def5678 feat: continuity"],
        }
    }), encoding="utf-8")
    r1 = pe.evaluate_continuity(pe.load_config(CFG, inp1))
    assert r1["elevated_budget"] is True
    assert r1["budget_chars"] == 1050
    assert "compact_epoch=3" in r1["summary"]
    assert "canonical_clis=" in r1["summary"]


def test_cli_guard_blocks_reinvention_across_arg_casings_and_allows_non_scratch(tmp_path: Path) -> None:
    deny_inp = tmp_path / "deny.json"
    deny_inp.write_text(json.dumps({
        "tool_event": {
            "tool_input": {
                "Path": ".scratch/adhoc_graph.py",
                "Content": "import sqlite3, ast\n# ast.parse symbols edges code_graph\n",
            }
        }
    }), encoding="utf-8")
    res_deny = pe.evaluate_cli_guard(pe.load_config(CFG, deny_inp))
    assert res_deny["decision"] == "deny"
    assert res_deny["code"] == "CANONICAL_CLI_REINVENTION_REFUSED"
    assert res_deny["matched_cli"] == "pwos-code-graph"

    allow_inp = tmp_path / "allow.json"
    allow_inp.write_text(json.dumps({
        "tool_event": {
            "tool_input": {
                "file_path": "src/patchwork_os/code_graph.py",
                "content": "import sqlite3, ast\n# symbols edges code_graph\n",
            }
        }
    }), encoding="utf-8")
    res_allow = pe.evaluate_cli_guard(pe.load_config(CFG, allow_inp))
    assert res_allow["decision"] == "allow"


def test_incremental_multi_map_extraction_preserves_first_seen_and_finds_bridges(tmp_path: Path) -> None:
    db = tmp_path / "patterns.sqlite3"
    nodes = []
    for idx in range(8):
        nodes.append({
            "map_name": "code_graph" if idx < 4 else "control_plane_map",
            "node_id": f"mod_{idx % 4}.py",
            "observed_utc": f"2026-12-2{idx // 4}T10:0{idx}:00Z",
            "priority_score": round(0.2 + 0.1 * (idx % 4), 3),
            "features": {
                "in_degree_log": float(idx % 3),
                "out_degree_log": float((idx + 1) % 3),
                "centrality_ratio": 0.5,
                "ambiguity_or_risk": 0.1 * (idx % 4),
                "orphan_flag": 1.0 if idx % 4 == 0 else 0.0,
                "staleness_norm": 0.2,
                "cross_map_links": 0.8,
                "health_signal": 0.7,
            },
        })
    inp = tmp_path / "maps.json"
    inp.write_text(json.dumps({"map_nodes": nodes}), encoding="utf-8")
    cfg = pe.load_config(CFG, inp, [f"extractor.db_path={db.as_posix()}"])

    r1 = pe.extract_patterns(cfg)
    assert r1["ok"] is True
    assert r1["domain"] == "multi_map"
    assert r1["ingest_delta"]["inserted_new"] == 8
    assert r1["train_cutoff_utc"] <= r1["val_start_utc"]
    assert 1 <= len(r1["archetypes"]) <= 4
    assert len(r1["cross_map_bridges"]) == 4

    con = sqlite3.connect(str(db))
    first_before = dict(con.execute("SELECT item_key, first_seen_utc FROM extracted_items").fetchall())
    con.close()

    r2 = pe.extract_patterns(cfg)
    assert r2["ingest_delta"]["inserted_new"] == 0
    assert r2["ingest_delta"]["skipped_unchanged"] == 8

    con = sqlite3.connect(str(db))
    first_after = dict(con.execute("SELECT item_key, first_seen_utc FROM extracted_items").fetchall())
    con.close()
    assert first_after == first_before


def test_cli_contract_and_locked_key_refusal(capsys) -> None:
    assert cli.main(["pattern-extract", "--config-json", str(CFG), "contract"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["canonical_cli_count"] >= 4
    assert out["repo_map_source_count"] >= 5 and out["skill_alias_count"] >= 4
    assert cli.main(["pattern-extract", "--config-json", str(CFG), "--set", "read_only_sources=false", "contract"]) == 2
    err = json.loads(capsys.readouterr().err)
    assert err["code"] == "LOCKED_KEY_OVERRIDE_REFUSED"


def test_resolve_skill_aliases_recovers_mid_prompt_and_aliased_tokens(tmp_path: Path, capsys) -> None:
    inp = tmp_path / "prompt.json"
    inp.write_text(json.dumps({
        "prompt_text": "Investigate issue via /pwos-pattern-extraction and then run $pwos-feature /pwos-learn"
    }), encoding="utf-8")
    assert cli.main(["pattern-extract", "--config-json", str(CFG), "--input-json", str(inp), "resolve-aliases"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert "pwos-pattern-extract" in out["canonical_skills"]
    assert "pwos-feature-factory" in out["canonical_skills"]
    assert "pwos-learn" in out["canonical_skills"]
    assert out["aliased_count"] == 2
    assert out["mid_prompt_recovered"] >= 2


def test_collect_repo_maps_and_synthesize_upgrades_closed_loop(tmp_path: Path, capsys) -> None:
    db = tmp_path / "repo_maps.sqlite3"
    inp = tmp_path / "repo.json"
    inp.write_text(json.dumps({"repo_root": REPO_ROOT.as_posix()}), encoding="utf-8")
    assert cli.main([
        "pattern-extract",
        "--config-json", str(CFG),
        "--input-json", str(inp),
        "--set", f"extractor.db_path={db.as_posix()}",
        "synthesize-upgrades",
    ]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["domain"] == "multi_map"
    assert len(out["candidates"]) >= 1
    for cand in out["candidates"]:
        assert cand["disposition"] in ("eliminate", "automate", "delegate", "defer")
        assert cand["synergistic_assimilation"]
        assert cand["counterpart_limit_coverage"]
