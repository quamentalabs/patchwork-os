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


# ---------------------------------------------------------------------------
# R2 regressions: measurement completeness (F06), one active-surface scope (F07),
# raw-byte splicing (F11) and the host-rules adoption template.
# ---------------------------------------------------------------------------

HOST_ONLY = {"surfaces": ["host_rules"]}


def test_missing_source_is_not_measured_and_fails_verify_parity(sandbox: Path, capsys) -> None:
    cfg = ms.load_config(CONFIG, HOST_ONLY, [f"repo_root={sandbox.as_posix()}"])
    ms.apply_sync(ms.plan_sync(cfg), execute=True)
    synced = ms.probe(cfg)
    assert synced["parity_status"] == "in_sync" and synced["measurement"]["complete"] is True
    inp = sandbox / "host-only.json"
    inp.write_text(json.dumps(HOST_ONLY), encoding="utf-8")
    sets = ["--input-json", str(inp), "--set", f"repo_root={sandbox.as_posix()}"]
    assert ms.main(["--config-json", str(CONFIG), *sets, "verify-parity"]) == 0
    capsys.readouterr()

    (sandbox / "config/machine_sync/host-rules.example.json").unlink()
    missing = ms.probe(cfg)
    assert missing["parity_status"] == "not_measured" and missing["drift_reasons"] == []
    assert missing["measurement"]["complete"] is False
    assert missing["measurement"]["not_measured"] == ["host_rules:host_rule_source_missing"]
    assert ms.main(["--config-json", str(CONFIG), *sets, "verify-parity"]) == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["parity_status"] == "not_measured"


def test_runtime_without_target_is_counted_per_runtime(sandbox: Path) -> None:
    layer = {**HOST_ONLY, "runtime_targets": {"muse": {"instructions": None}}}
    cfg = ms.load_config(CONFIG, layer, [f"repo_root={sandbox.as_posix()}"])
    ms.apply_sync(ms.plan_sync(cfg), execute=True)
    result = ms.probe(cfg)
    assert result["drift_reasons"] == [] and result["parity_status"] == "not_measured"
    assert result["measurement"]["not_measured"] == ["host_rules:muse:runtime_has_no_instructions_target"]
    assert result["measurement"]["per_surface"] == {"host_rules": "partially_measured"}


def test_active_surface_scope_is_shared_by_plan_probe_and_sync(sandbox: Path, capsys) -> None:
    # Inactive sources are never read: removing them must not change a host_rules-only run.
    for name in ("hook-registry.example.json", "mcp-catalog.example.json"):
        (sandbox / "config/machine_sync" / name).unlink()
    cfg = ms.load_config(CONFIG, HOST_ONLY, [f"repo_root={sandbox.as_posix()}"])
    actions = ms.plan_sync(cfg)
    assert {a["surface"] for a in actions} == {"host_rules"} and len(actions) == len(cfg["runtimes"])
    result = ms.probe(cfg)
    assert set(result["surfaces"]) == {"host_rules"} and result["measurement"]["active_surfaces"] == ["host_rules"]
    inp = sandbox / "host-only.json"
    inp.write_text(json.dumps(HOST_ONLY), encoding="utf-8")
    assert ms.main(["--config-json", str(CONFIG), "--input-json", str(inp), "resolve-plan"]) == 0
    assert json.loads(capsys.readouterr().out)["surfaces"] == ["host_rules"]
    for bad, code in (({"surfaces": ["host_rules", "pager"]}, "SURFACE_UNKNOWN"), ({"surfaces": []}, "SURFACES_INVALID"),
                      ({"surfaces": "host_rules"}, "SURFACES_INVALID")):
        with pytest.raises(ms.SyncRefusal) as exc:
            ms.plan_sync(ms.load_config(CONFIG, bad, [f"repo_root={sandbox.as_posix()}"]))
        assert exc.value.code == code


@pytest.mark.parametrize("newline_prefix,newline_suffix", [("\r\n", "\r\n"), ("\n", "\r\n"), ("\r\n", "\n")])
def test_splice_preserves_crlf_and_mixed_bytes_outside_the_block(sandbox: Path, newline_prefix: str,
                                                                newline_suffix: str) -> None:
    cfg = ms.load_config(CONFIG, HOST_ONLY, [f"repo_root={sandbox.as_posix()}"])
    target = sandbox / ".patchwork/machine-sync/codex/AGENTS.md"
    target.parent.mkdir(parents=True)
    prefix = f"owner line 1{newline_prefix}owner line 2{newline_prefix}{newline_prefix}"
    suffix = f"{newline_suffix}owner tail{newline_suffix}"
    stale = f"{MARKERS['begin']} sha256=0 -->{newline_prefix}old{newline_prefix}{MARKERS['end']}"
    target.write_bytes((prefix + stale + suffix).encode("utf-8"))
    planned = [a for a in ms.plan_sync(cfg) if a["runtime"] == "codex"]
    assert [a["action"] for a in planned] == ["replace"]
    text = planned[0]["text"]
    assert text.startswith(prefix) and text.endswith(suffix)
    ms.apply_sync(planned, execute=True)
    raw = target.read_bytes().decode("utf-8")
    assert raw.startswith(prefix) and raw.endswith(suffix)
    begin_line = raw[len(prefix):].split("\n", 1)[0]
    assert begin_line.endswith("\r") == (newline_prefix == "\r\n")
    assert [a["action"] for a in ms.plan_sync(cfg) if a["runtime"] == "codex"] == ["unchanged"]


def test_host_rules_template_adopts_management_without_touching_owner_text() -> None:
    template = (REPO_ROOT / "templates/host-rules.example.md").read_text(encoding="utf-8")
    assert ms.classify_existing(template, MARKERS) == "single_block"
    source = json.loads((REPO_ROOT / "config/machine_sync/host-rules.example.json").read_text(encoding="utf-8"))
    block = ms.render_host_rule_block(source, "cc", MARKERS)
    action, text = ms.splice_block(template, block, MARKERS)
    head = template[:template.index(MARKERS["begin"])]
    tail = template[template.index(MARKERS["end"]) + len(MARKERS["end"]) + 1:]
    assert action == "replace" and text == head + block + tail
    assert ms.splice_block(text, block, MARKERS)[0] == "unchanged"
    for rule_id in ("query-before-absence", "evidence-before-claims", "fix-at-source", "runtime-state-untracked"):
        assert f"`{rule_id}`" in block
