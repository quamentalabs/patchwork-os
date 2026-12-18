# SPDX-License-Identifier: Apache-2.0
"""Code graph: WAL + FTS5 schema, incremental rebuild, Markdown links and portability findings."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from patchwork_os import code_graph as cg

REPO_ROOT = Path(__file__).resolve().parents[1]


def _fixture(root: Path) -> None:
    (root / "pkg").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "pkg" / "alpha.py").write_text(
        '"""Alpha module."""\nimport json\nfrom os import path\n\n'
        'class Planner:\n    """Plans tranches."""\n    def build(self):\n        return 1\n\n'
        'def resolve_layers():\n    """Resolve config layers."""\n    return json.dumps({})\n',
        encoding="utf-8")
    (root / "docs" / "guide.md").write_text(
        "# Guide\n\nSee [alpha](../pkg/alpha.py) and [missing](./nope.md) and [web](https://example.org).\n"
        "## Section\n\n```\n[ignored](in-fence.md)\n```\n", encoding="utf-8")


def test_build_schema_wal_fts_and_search(tmp_path: Path) -> None:
    _fixture(tmp_path)
    db = tmp_path / ".patchwork" / "g.sqlite3"
    report = cg.build_graph(tmp_path, db)
    assert report["journal_mode"] == "wal"
    assert report["indexed"] == 2 and report["unchanged"] == 0
    assert report["counts"]["symbols"] >= 6
    hits = cg.search(db, "resolve_layers")
    assert hits["engine"] in ("fts5", "like")
    assert hits["hits"][0]["qualname"] == "pkg.alpha.resolve_layers"
    method = cg.search(db, "build")
    assert any(h["qualname"] == "pkg.alpha.Planner.build" and h["kind"] == "method" for h in method["hits"])
    with sqlite3.connect(db) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {"files", "symbols", "edges", "portability"} <= tables


def test_incremental_rebuild_and_removal(tmp_path: Path) -> None:
    _fixture(tmp_path)
    db = tmp_path / "g.sqlite3"
    cg.build_graph(tmp_path, db)
    again = cg.build_graph(tmp_path, db)
    assert again["indexed"] == 0 and again["unchanged"] == 2
    (tmp_path / "pkg" / "alpha.py").write_text("def renamed():\n    return 2\n", encoding="utf-8")
    changed = cg.build_graph(tmp_path, db)
    assert changed["indexed"] == 1
    assert cg.search(db, "renamed")["hits"]
    assert not [h for h in cg.search(db, "resolve_layers")["hits"] if h["qualname"].endswith("resolve_layers")]
    (tmp_path / "docs" / "guide.md").unlink()
    removed = cg.build_graph(tmp_path, db)
    assert removed["removed"] == 1


def test_markdown_links_broken_and_portability(tmp_path: Path) -> None:
    _fixture(tmp_path)
    (tmp_path / "docs" / "wiki.md").write_text("Old style [[Some Page]] link.\n", encoding="utf-8")
    db = tmp_path / "g.sqlite3"
    cg.build_graph(tmp_path, db)
    report = cg.link_report(db)
    targets = {b["target"] for b in report["broken_links"]}
    assert targets == {"docs/nope.md"}
    assert report["plain_markdown_ok"] is False
    assert report["portability_findings"][0]["code"] == "WIKILINK_CONSTRUCT"
    nb = cg.neighbors(db, "pkg/alpha.py")
    assert {e["src_path"] for e in nb["inbound"]} == {"docs/guide.md"}
    assert any(e["target"] == "json" for e in nb["outbound"])


def test_extract_python_syntax_error_is_reported_not_raised() -> None:
    out = cg.extract_python("bad.py", "def x(:\n")
    assert out["symbols"] == [] and out["errors"][0]["code"] == "PY_SYNTAX_ERROR"


def test_cli_build_search_links_on_repository_knowledge(tmp_path: Path, capsys) -> None:
    cfg = REPO_ROOT / "config" / "code_graph.example.json"
    db = tmp_path / "repo.sqlite3"
    sets = ["--set", f"graph.repo_root={REPO_ROOT.as_posix()}", "--set", f"graph.db_path={db.as_posix()}"]
    assert cg.main(["--config-json", str(cfg), *sets, "build"]) == 0
    built = json.loads(capsys.readouterr().out)
    assert built["ok"] is True and built["counts"]["files"] > 50
    assert cg.main(["--config-json", str(cfg), *sets, "--set", "query=resolve_locked_config", "search"]) == 0
    hits = json.loads(capsys.readouterr().out)["hits"]
    assert any(h["qualname"].endswith("config_loader.resolve_locked_config") for h in hits)
    assert cg.main(["--config-json", str(cfg), *sets, "links"]) == 0
    links = json.loads(capsys.readouterr().out)
    knowledge = [f for f in links["portability_findings"] if f["path"].startswith("knowledge/")]
    assert knowledge == []
    assert cg.main(["--config-json", str(cfg), "--set", "schema_version=2", "build"]) == 2
