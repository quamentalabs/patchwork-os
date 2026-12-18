# SPDX-License-Identifier: Apache-2.0
"""Machine sync: OS-agnostic path templates, 5-surface drift, dry-run sync roundtrip, refusals."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from patchwork_os import machine_sync as ms
from patchwork_os.config_loader import ConfigRefusal

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / "config" / "machine_sync.example.json"
MARKERS = {"begin": "<!-- PWOS-HOST-RULES:BEGIN", "end": "<!-- PWOS-HOST-RULES:END -->"}


@pytest.fixture()
def sandbox(tmp_path: Path) -> Path:
    shutil.copytree(REPO_ROOT / "config", tmp_path / "config")
    shutil.copytree(REPO_ROOT / "skills" / "pwos-tdd", tmp_path / "skills" / "pwos-tdd")
    return tmp_path


def _cfg(sandbox: Path, *extra: str) -> dict:
    return ms.load_config(CONFIG, None, [f"repo_root={sandbox.as_posix()}", *extra])


def test_path_templates_are_os_agnostic_and_refuse_absolute(tmp_path: Path) -> None:
    assert ms.resolve_target("~/.runtime/settings.json", home=tmp_path) == tmp_path / ".runtime" / "settings.json"
    assert ms.resolve_target("{repo_root}/x/y.json", roots={"repo_root": "base"}) == Path("base/x/y.json")
    for raw in ("/etc/passwd", "C:/Users/someone/x", "C:\\Users\\someone\\x"):
        with pytest.raises(ms.SyncRefusal) as exc:
            ms.resolve_target(raw, roots={"repo_root": "base"})
        assert exc.value.code == "ABSOLUTE_PATH_REFUSED"
    with pytest.raises(ms.SyncRefusal):
        ms.resolve_target("{unknown_root}/x", roots={"repo_root": "base"})


def test_host_rule_block_splice_preserves_unmanaged_text() -> None:
    source = json.loads((REPO_ROOT / "config/machine_sync/host-rules.example.json").read_text(encoding="utf-8"))
    block = ms.render_host_rule_block(source, "codex", MARKERS)
    assert block == ms.render_host_rule_block(source, "codex", MARKERS)
    assert ms.splice_block("", block, MARKERS)[0] == "create"
    assert ms.splice_block("user text only\n", block, MARKERS)[0] == "refuse_unmanaged"
    assert ms.splice_block(MARKERS["begin"] + "\n" + MARKERS["begin"], block, MARKERS)[0] == "refuse_malformed"
    stale = "intro\n" + block.replace("Enforcement in this runtime", "Old text") + "outro\n"
    action, text = ms.splice_block(stale, block, MARKERS)
    assert action == "replace" and text == "intro\n" + block + "outro\n"
    assert ms.splice_block(text, block, MARKERS)[0] == "unchanged"
    findings = ms.coverage_findings(source, ["cc", "codex", "agy", "kiro", "muse"])
    assert "UNENFORCED_EVERYWHERE:evidence-before-claims" not in findings
    assert "SINGLE_RUNTIME_ENFORCEMENT:settings-pin:cc" in findings


def test_nested_mismatch_mcp_normalization_and_skill_digest(tmp_path: Path) -> None:
    assert ms.nested_mismatches({"a": {"b": 1, "c": 2}}, {"a": {"b": 1}}) == []
    assert ms.nested_mismatches({"a": {"b": 2}}, {"a": {"b": 1, "d": 0}}) == ["a.b", "a.d"]
    servers = ms.normalize_mcp_servers({"mcpServers": {"s": {"command": "x", "args": ["1"], "env": {"K": "secret"}}}})
    assert servers == {"s": {"command": "x", "args": ["1"], "env_keys": ["K"]}}
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text("a\n", encoding="utf-8")
    first = ms.skill_package_digest(pkg)["digest"]
    (pkg / "SKILL.md").write_text("b\n", encoding="utf-8")
    assert ms.skill_package_digest(pkg)["digest"] != first
    (pkg / "link").symlink_to(pkg / "SKILL.md")
    with pytest.raises(ms.SyncRefusal) as exc:
        ms.skill_package_digest(pkg)
    assert exc.value.code == "PACKAGE_LINK_REFUSED"


def test_audit_sync_roundtrip_reaches_parity_except_skills(sandbox: Path, capsys) -> None:
    cfg = _cfg(sandbox)
    before = ms.probe(cfg)
    assert before["parity_status"] == "drifted"
    assert any(r.startswith("host_rules:PROJECTION_ABSENT") for r in before["drift_reasons"])
    dry = ms.apply_sync(ms.plan_sync(cfg), execute=False)
    assert dry and all(r["written"] is False for r in dry)
    assert not (sandbox / ".patchwork").exists()
    written = ms.apply_sync(ms.plan_sync(cfg), execute=True)
    assert all(r["written"] for r in written if r["action"] in ("create", "replace"))
    after = ms.probe(cfg)
    assert all(reason.startswith("skills:") for reason in after["drift_reasons"]), after["drift_reasons"]
    assert {a["action"] for a in ms.plan_sync(cfg)} == {"unchanged"}
    # user edits outside the managed block survive a later sync
    target = sandbox / ".patchwork/machine-sync/codex/AGENTS.md"
    target.write_text("operator note\n" + target.read_text(encoding="utf-8"), encoding="utf-8")
    assert {a["action"] for a in ms.plan_sync(cfg) if a["surface"] == "host_rules"} == {"unchanged"}
    # verify-parity exit code reflects drift; refusals exit 2
    sets = ["--set", f"repo_root={sandbox.as_posix()}"]
    assert ms.main(["--config-json", str(CONFIG), *sets, "verify-parity"]) == 1
    capsys.readouterr()
    assert ms.main(["--config-json", str(CONFIG), *sets, "--set", "authority=write_anything", "audit"]) == 2
    assert ms.main(["--config-json", str(CONFIG), *sets, "--set", "surfaces=[]", "--set", "repo_root=.", "audit"]) == 2


def test_config_refusals(sandbox: Path) -> None:
    with pytest.raises(ConfigRefusal) as exc:
        ms.load_config(CONFIG, {"forbid_external_push": False})
    assert exc.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"
    weak = json.loads(CONFIG.read_text(encoding="utf-8"))
    weak["security_locked_keys"].remove("forbid_external_push")
    with pytest.raises(ms.SyncRefusal) as exc_weak:
        ms.load_config(weak)
    assert exc_weak.value.code == "CONFIG_INVALID"
    bad_target = {"runtime_targets": {"cc": {"instructions": "/etc/host-rules.md"}}}
    cfg = ms.load_config(CONFIG, bad_target, [f"repo_root={sandbox.as_posix()}"])
    with pytest.raises(ms.SyncRefusal) as exc_abs:
        ms.probe(cfg)
    assert exc_abs.value.code == "ABSOLUTE_PATH_REFUSED"
