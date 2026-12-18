# SPDX-License-Identifier: Apache-2.0
"""Verification test suite for Cockpit v2 reference skeleton, visual brief renderer, and FS safety."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from patchwork_os import (
    artifact_renderer as ar,
    cockpit_contracts as cc,
    cockpit_entry as ce,
    domain_cmd_store as dcs,
    fs_safety as fs,
)
from patchwork_os.harness_audit import audit_tier0_repository_gates
from patchwork_os.skills_registry import validate_skills_directory

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_ROOT = REPO_ROOT / "config"
TEMPLATE_ROOT = REPO_ROOT / "templates" / "canonical-visual-brief"
RESOURCES_ROOT = REPO_ROOT / "src" / "patchwork_os" / "resources"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_cockpit_entry_precedence_and_locked_refusals(tmp_path: Path) -> None:
    cfg = CONFIG_ROOT / "cockpit_entry.example.json"
    inp = tmp_path / "entry.input.json"
    inp.write_text(json.dumps({"port": 42000, "open_browser": False}), encoding="utf-8")

    opts, sha = ce.load_effective_options(cfg, input_path=inp, overrides=["port=42001", "timeout_s=25"])
    assert sha.startswith("sha256:")
    assert opts["port"] == 42001
    assert opts["open_browser"] is False
    assert opts["timeout_s"] == 25

    with pytest.raises(ce.CockpitEntryError) as exc_lock:
        ce.load_effective_options(cfg, overrides=["allowed_hosts=0.0.0.0"])
    assert exc_lock.value.code == "SECURITY_LOCKED_KEY_REFUSED"

    with pytest.raises(ce.CockpitEntryError) as exc_host:
        ce.load_effective_options(cfg, overrides=["host=0.0.0.0"])
    assert exc_host.value.code == "NON_LOOPBACK_REFUSED"


def test_cockpit_entry_cmd_matchers_port_audit_and_dry_run(tmp_path: Path) -> None:
    assert ce.is_server_cmdline("python -m patchwork_os.cockpit_server serve --host 127.0.0.1 --port 41234", 41234)
    assert not ce.is_server_cmdline("python -m patchwork_os.cockpit_server serve --port 41299", 41234)
    assert not ce.is_server_cmdline("tmux new-session -s work", 41234)

    assert ce.is_tunnel_cmdline("ssh -N -L 127.0.0.1:41234:127.0.0.1:41234 example-host", "127.0.0.1", 41234, "example-host")
    assert not ce.is_tunnel_cmdline("ssh example-host tmux attach", "127.0.0.1", 41234, "example-host")

    state_dir = tmp_path / ".pwos"
    sid = ce.service_identity_sha256("127.0.0.1", 41234, state_dir)

    assert ce.audit_singleton_and_port(host="127.0.0.1", port=41234, state_dir=state_dir, listeners=[])["status"] == "clear"
    owned = ce.audit_singleton_and_port(
        host="127.0.0.1", port=41234, state_dir=state_dir,
        listeners=[{"pid": 1234, "host": "127.0.0.1", "port": 41234,
                    "cmdline": "python -m patchwork_os.cockpit_server serve --port 41234"}],
        lock_record={"pid": 1234, "service_identity_sha256": sid},
    )
    assert owned["status"] == "owned_running" and owned["reusable"] is True

    with pytest.raises(ce.CockpitEntryError) as exc_foreign:
        ce.audit_singleton_and_port(
            host="127.0.0.1", port=41234, state_dir=state_dir,
            listeners=[{"pid": 9999, "host": "127.0.0.1", "port": 41234, "cmdline": "python -m http.server 41234"}],
        )
    assert exc_foreign.value.code == "PORT_HELD_BY_FOREIGN_SERVICE"

    with pytest.raises(ce.CockpitEntryError) as exc_dup:
        ce.audit_singleton_and_port(
            host="127.0.0.1", port=41234, state_dir=state_dir,
            listeners=[
                {"pid": 1001, "host": "127.0.0.1", "port": 41234, "cmdline": "python -m patchwork_os.cockpit_server serve --port 41234"},
                {"pid": 1002, "host": "127.0.0.1", "port": 41234, "cmdline": "python -m patchwork_os.cockpit_server serve --port 41234"},
            ],
        )
    assert exc_dup.value.code == "DUPLICATE_PORT_LISTENERS"

    r = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", str(REPO_ROOT / "src" / "patchwork_os" / "cockpit_entry.py"),
         "--config", str(CONFIG_ROOT / "cockpit_entry.example.json"), "--dry-run"],
        capture_output=True, shell=False, creationflags=NO_WINDOW,
    )
    assert r.returncode == 0
    doc = json.loads(r.stdout.decode("utf-8"))
    assert doc["ok"] is True and doc["mode"] == "dry_run" and doc["base_url"] == "http://127.0.0.1:41234/"


def test_sidecar_xterm_launch_bus_ml4_and_deploy_v3_contracts() -> None:
    assert cc.should_escape_collapse_sidecar(side_expanded=True, quarry_elevated=False, active_tag="div", inside_terminal=False)
    assert not cc.should_escape_collapse_sidecar(side_expanded=True, quarry_elevated=True, active_tag="div", inside_terminal=False)
    assert not cc.should_escape_collapse_sidecar(side_expanded=True, quarry_elevated=False, active_tag="input", inside_terminal=False)
    assert not cc.should_escape_collapse_sidecar(side_expanded=True, quarry_elevated=False, active_tag="div", inside_terminal=True)

    dims = cc.propose_terminal_size(960, 600, 0.6, 14)
    assert 20 <= dims["cols"] <= 400 and 5 <= dims["rows"] <= 200
    assert cc.next_key_batch("hello\rworld") == "hello"
    assert cc.next_key_batch("\rworld") == "\r"

    catalog = {
        "default_workspace": "worktree",
        "families": {
            "family-a": {
                "enabled": True,
                "models": ["example-model-a"],
                "efforts": ["low", "high"],
                "allow_custom_model": True,
                "permission_modes": ["standard", "workspace_auto", "bypass"],
            }
        },
    }
    ok = cc.validate_launch_request(
        {"family": "family-a", "model": "example-model-a", "effort": "high", "workspace": "worktree", "permission": "workspace_auto"},
        catalog,
    )
    assert ok["permission"] == "workspace_auto"
    with pytest.raises(cc.ContractRefusal) as exc_ro:
        cc.validate_launch_request(
            {"family": "family-a", "model": "example-model-a", "effort": "high", "workspace": "ssot-ro", "permission": "bypass"},
            catalog,
        )
    assert exc_ro.value.code == "PERMISSION_REFUSED_ON_SSOT_RO"

    m1 = cc.build_bus_envelope(seq=1, msg_id="msg-1", from_session="operator", to_session="worker-1", kind="request", body="Run checks")
    m2 = cc.build_bus_envelope(seq=2, msg_id="msg-2", from_session="worker-1", to_session="operator", kind="reply", body="All green", prev_sha256=m1["sha256"])
    assert len(m1["sha256"]) == 64 and m2["prev_sha256"] == m1["sha256"]

    rev = "0123456789abcdef0123456789abcdef01234567"
    manifest = cc.build_ml4_manifest(
        run_id="sample-run-01", producer_revision=rev,
        files=[{"name": "report.report.json", "content": '{"schema":"pwos-report-v1"}'}],
        title="Sample Report",
    )
    assert cc.verify_ml4_roundtrip(manifest, {**manifest, "hash_mismatch": False})["verified"] is True
    with pytest.raises(cc.ContractRefusal) as exc_mm:
        cc.verify_ml4_roundtrip(manifest, {**manifest, "hash_mismatch": True})
    assert exc_mm.value.code == "ML4_VERIFY_HASH_MISMATCH"

    chain: list[dict] = []
    d1 = cc.append_decision_row(chain, kind="artifact_verdict", decision_id="dec-1", actor="operator", payload={"run_id": "sample-run-01", "verdict": "approve"})
    d2 = cc.append_decision_row(chain, kind="quarry_choice", decision_id="dec-2", actor="operator", payload={"question_id": "q-1", "option_id": "opt-a"})
    assert d1["seq"] == 1 and d2["seq"] == 2 and d2["prev_sha256"] == d1["sha256"]

    valid_md = f"""## M1 Operator verbatim intent
Verify clean-room skeleton contracts thoroughly.

## AI notes
composer_family: family-a
validator_family: family-b
synthesizer_family: family-c
revision: {rev}
M2: Scoped to skeleton modules and contracts.
M3: Audited boundary files before editing.
M4: Checked refusal paths and invariants.
M5: Confirmed zero hardcoding precedence.
M6: Verified clean-room isolation.
M7: src/patchwork_os/cockpit_entry.py:120 verified singleton port audit behavior.
M8: command: pytest -q => all tests passed cleanly.
M9: not_run: live remote SSH tunnel deferred until host binding.
M10: Cross-family adversarial check bound to revision {rev}.
M11: tests/test_reference_skeleton.py:18 confirmed clean-room pass.
Plan: Validate all five cockpit architecture domains.
Purpose: Ensure clean-room readiness before review.
Procedure: Run unit tests, static lint, and resource mirror parity.
Reason: Prevent drift and regressions.
Reference: docs/architecture/cockpit-v2-reference-architecture.md.
Result: All staged reference contracts verified green.
Forward: Constructed minimal clean-room contracts from spec.
Reverse: Audited against baseline files.
Roundtrip: Re-verified deterministic hashes and schema parsing.
kk: Local config precedence and ML-4 manifest hashing verified.
ku: Remote multi-host load profile remains unmeasured.
uk: Cross-platform terminal font fallback edge cases noted.
uu: Future CLI flag changes remain unknown.
no-tradeoff: Kept safety guards intact without weakening checks.
synergistic assimilation: Unified cockpit, visual brief, and deploy-v3 contracts.
counterpart limit coverage: Static lint paired with isolated headless browser checks.
RuntimeAcceptance: not_run: live vendor CLI dispatch out of skeleton scope.
LearningAcceptance: not_run: next-session adoption measured separately.
"""
    assert cc.validate_deploy_v3_response(valid_md, allowed_families=("family-a", "family-b", "family-c"), expected_revision=rev)["ok"] is True
    bad_md = valid_md.replace("validator_family: family-b", "validator_family: family-a")
    with pytest.raises(cc.ContractRefusal) as exc_fam:
        cc.validate_deploy_v3_response(bad_md, allowed_families=("family-a", "family-b", "family-c"), expected_revision=rev)
    assert "DISTINCT_FAMILIES_REQUIRED" in str(exc_fam.value)


def test_domain_cmd_store_monotonic_pid_and_receipt_gate(tmp_path: Path) -> None:
    store = tmp_path / "domain_store"
    g_new = {"nodes": [{"id": "root", "label": "Sample Hub", "kind": "api", "source": "sample", "detail": "ok", "as_of": "2026-12-14T12:00:00Z"}], "edges": []}
    g_old = {"nodes": [{"id": "root", "label": "Older Hub", "kind": "api", "source": "sample", "detail": "old", "as_of": "2026-12-10T12:00:00Z"}], "edges": []}
    v_new = dcs.publish_snapshot(store, "2026-12-14T12:00:00Z", {"example-api-map.json": g_new})
    v_old = dcs.publish_snapshot(store, "2026-12-10T12:00:00Z", {"example-api-map.json": g_old})
    assert dcs.project_view(store, "example-api-map.json")["version"] == v_new
    assert dcs.project_view(store, "example-api-map.json", version=v_old)["nodes"][0]["label"] == "Older Hub"
    assert dcs.check_loopback_host_header("127.0.0.1:54328", 54328) is True
    assert dcs.check_loopback_host_header("evil.example:54328", 54328) is False

    own = dcs.check_foreign_host_pid_record(
        {"pid": 4242, "host_name": "example-host", "platform": "win32"},
        current_host="example-host", current_platform="win32",
    )
    assert own["owned"] is True
    with pytest.raises(dcs.DomainStoreError) as exc_fp:
        dcs.check_foreign_host_pid_record(
            {"pid": 4242, "host_name": "other-host", "platform": "linux"},
            current_host="example-host", current_platform="win32",
        )
    assert exc_fp.value.code == "FOREIGN_HOST_PID_RECORD"

    now = datetime(2026, 12, 14, 18, 0, 0, tzinfo=timezone.utc)
    ok_gate = dcs.validate_pre_action_receipt_gate(
        {"gate_pass": True, "overall_verdict": "PROCEED", "generated_at": "2026-12-14T18:00:05Z"},
        passing_verdicts=("PROCEED", "PROCEED_WITH_CAUTION", "TRIM_ADJUST"),
        now_utc=now,
    )
    assert ok_gate["ok"] is True
    with pytest.raises(dcs.DomainStoreError) as exc_hb:
        dcs.validate_pre_action_receipt_gate(
            {"gate_pass": True, "overall_verdict": "HOLD_REGIME_CHANGE", "generated_at": "2026-12-14T17:55:00Z"},
            passing_verdicts=("PROCEED", "HOLD_REGIME_CHANGE"),
            now_utc=now,
        )
    assert exc_hb.value.code == "RECEIPT_HARD_BLOCKED"


def test_artifact_renderer_determinism_allowlist_and_refusals(tmp_path: Path) -> None:
    cfg = TEMPLATE_ROOT / "config.json"
    inp = TEMPLATE_ROOT / "input.json"
    m1 = ar.load_effective_model(cfg, inp)
    h1 = ar.render_html(m1)
    h2 = ar.render_html(ar.load_effective_model(cfg, inp))
    assert hashlib.sha256(h1.encode("utf-8")).hexdigest() == hashlib.sha256(h2.encode("utf-8")).hexdigest()
    assert ar.lint_html(h1, audience="shareable") == []

    # Locked key refusal & unknown schema key refusal
    with pytest.raises(ar.ArtifactError) as exc_lock:
        ar.load_effective_model(cfg, inp, overrides=["silent_visual_only=false"])
    assert exc_lock.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"

    with pytest.raises(ar.ArtifactError) as exc_unk:
        ar.load_effective_model(cfg, inp, overrides=["unlisted_feature=true"])
    assert exc_unk.value.code == "UNKNOWN_SCHEMA_KEY"

    # Allowlist linter refuses unlisted HTML tags and external CDN assets
    bad_html = h1.replace("</main>", '<iframe src="https://cdn.example/x.js"></iframe></main>')
    codes = {f["code"] for f in ar.lint_html(bad_html)}
    assert "DISALLOWED_HTML_TAG" in codes and "EXTERNAL_NETWORK_ASSET" in codes


def test_fs_safety_atomic_cloud_symlink_subagent_and_cleanroom_scanner(tmp_path: Path) -> None:
    target = tmp_path / "state" / "record.json"
    fs.atomic_write_text(target, '{"ok":true}\n')
    assert target.read_text(encoding="utf-8") == '{"ok":true}\n'

    # Cloud offline attribute guard (synthetic mask avoids hydrating real cloud files)
    assert fs.is_cloud_offline_file(target, attr_mask=fs.WIN_ATTR_OFFLINE) is True
    assert fs.is_cloud_offline_file(target, attr_mask=0x20) is False
    with pytest.raises(fs.SafetyError) as exc_cl:
        fs.safe_read_local_bytes(target, attr_mask=fs.WIN_ATTR_RECALL_ON_DATA_ACCESS)
    assert exc_cl.value.code == "CLOUD_OFFLINE_FILE_REFUSED"
    assert fs.safe_read_local_bytes(target, attr_mask=0x20) == b'{"ok":true}\n'

    # Path confinement & traversal guard
    assert fs.assert_path_confined_no_symlink(tmp_path, target) == target.resolve()
    with pytest.raises(fs.SafetyError) as exc_esc:
        fs.assert_path_confined_no_symlink(tmp_path / "state", tmp_path / "state" / ".." / "outside.txt")
    assert exc_esc.value.code == "STATE_PATH_ESCAPE"

    # Subagent hook payload: plural, singular, and fail-closed mixed smuggling refusal
    plural = fs.normalize_subagent_hook_payload({"Subagents": [{"TypeName": "verifier", "Prompt": "check"}]})
    singular = fs.normalize_subagent_hook_payload({"TypeName": "verifier", "Role": "reviewer", "Prompt": "check", "Model": "example-m"})
    assert len(plural) == 1 and singular[0]["TypeName"] == "verifier" and singular[0]["Model"] == "example-m"
    with pytest.raises(fs.SafetyError) as exc_mix:
        fs.normalize_subagent_hook_payload({"Subagents": [{"TypeName": "a"}], "TypeName": "b", "Prompt": "smuggle"})
    assert exc_mix.value.code == "MIXED_SCHEMA_SMUGGLING_REFUSED"

    # Clean-room scanner positive and negative control
    sample_dir = tmp_path / "scan"
    sample_dir.mkdir()
    (sample_dir / "clean.md").write_text("neutral example text\n", encoding="utf-8")
    rules = [{"id": "test_net_ip", "pattern": r"\b198\.51\.100\.\d+\b"}]
    assert fs.audit_cleanroom_tree(sample_dir, rules)["valid"] is True
    (sample_dir / "leak.md").write_text("endpoint 198.51.100.5\n", encoding="utf-8")
    res = fs.audit_cleanroom_tree(sample_dir, rules)
    assert res["valid"] is False and res["finding_count"] == 1


def test_resource_mirror_parity_and_tier0_gates() -> None:
    mirrored_rels = (
        "docs/architecture/cockpit-v2-reference-architecture.md",
        "docs/architecture/clean-room-13axis-upgrade-roadmap.md",
        "skills/INDEX.md",
        "skills/pwos-cockpit-cmd/SKILL.md",
        "skills/pwos-domain-cmd/SKILL.md",
        "skills/pwos-artifact-render/SKILL.md",
        "skills/pwos-deploy-v3/SKILL.md",
        "templates/canonical-visual-brief/config.json",
        "templates/canonical-visual-brief/input.json",
        "templates/canonical-visual-brief/README.md",
    )
    for rel in mirrored_rels:
        top = REPO_ROOT / rel
        res = RESOURCES_ROOT / rel
        assert top.is_file(), f"missing top-level {rel}"
        assert res.is_file(), f"missing resources mirror {rel}"
        assert top.read_bytes() == res.read_bytes(), f"mirror drift: {rel}"

    assert validate_skills_directory(REPO_ROOT / "skills")["valid"] is True
    assert audit_tier0_repository_gates(REPO_ROOT)["valid"] is True


def test_leading_and_empty_dot_segments_refused_in_config_loader() -> None:
    import pytest
    from patchwork_os.config_loader import parse_manual_kv_pairs

    for bad in (".kind=pwned", "a..b=1", "a.=1", "..=1"):
        with pytest.raises(ValueError, match="empty segment"):
            parse_manual_kv_pairs([bad])
