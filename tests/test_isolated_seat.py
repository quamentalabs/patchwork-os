# SPDX-License-Identifier: Apache-2.0
"""Executable stress and contract tests for single/multi-machine WSL isolated seat deploy."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from patchwork_os import cli, isolated_seat

REPO_ROOT = Path(__file__).resolve().parents[1]
CFG_PATH = REPO_ROOT / "config" / "isolated_seat.example.json"


def test_single_and_multi_machine_launch_plans_and_locks() -> None:
    cfg_single = isolated_seat.load_config(CFG_PATH)
    p1 = isolated_seat.render_seat_launch_plan(
        cfg=cfg_single,
        wave_id="w01",
        seat_id="s01",
        adapter_id="cc",
        model_id="family-a-model-1",
    )
    assert p1["ok"] is True
    assert p1["topology"] == "single_machine_wsl"
    assert p1["transport_argv"][0] == "wsl.exe"
    assert p1["session_name"] == "seat-w01--s01"
    assert p1["tmux_exact_session_target"] == "=seat-w01--s01"
    assert p1["tmux_exact_pane_target"] == "=seat-w01--s01:"
    assert p1["runner_script_lf_only"] is True
    assert "-u" in p1["seat_argv"] and "HTTP_PROXY" in p1["seat_argv"]

    cfg_multi = isolated_seat.load_config(CFG_PATH, set_pairs=["topology=multi_machine_ssh_wsl"])
    p2 = isolated_seat.render_seat_launch_plan(
        cfg=cfg_multi,
        wave_id="w01",
        seat_id="s02",
        adapter_id="kiro",
        model_id="family-b-model-1",
        live_catalog_models=["family-b-model-1", "family-c-model-1"],
    )
    assert p2["topology"] == "multi_machine_ssh_wsl"
    assert p2["transport_argv"][0] == "ssh"
    assert "BatchMode=yes" in p2["transport_argv"]
    assert "StrictHostKeyChecking=yes" in p2["transport_argv"]
    assert "base64 -di" in p2["transport_argv"][-1]

    # Refuses implicit model alias on multi-family kiro adapter
    with pytest.raises(isolated_seat.IsolatedSeatRefusal) as exc_auto:
        isolated_seat.render_seat_launch_plan(
            cfg=cfg_multi, wave_id="w01", seat_id="s03", adapter_id="kiro", model_id="auto"
        )
    assert exc_auto.value.code == "MODEL_EXPLICIT_REQUIRED"

    # Refuses model absent from live catalog
    with pytest.raises(isolated_seat.IsolatedSeatRefusal) as exc_cat:
        isolated_seat.render_seat_launch_plan(
            cfg=cfg_multi,
            wave_id="w01",
            seat_id="s04",
            adapter_id="kiro",
            model_id="unlisted-model",
            live_catalog_models=["family-b-model-1"],
        )
    assert exc_cat.value.code == "MODEL_NOT_IN_LIVE_CATALOG"


def test_drvfs_bypass_and_lease_prefix_refusals() -> None:
    cfg = isolated_seat.load_config(CFG_PATH)
    # DrvFS active kit refused
    with pytest.raises(isolated_seat.IsolatedSeatRefusal) as exc_drv:
        isolated_seat.validate_posix_arena(
            "/mnt/c/temp/kit",
            forbid_drvfs=True,
            drvfs_prefix_regex=cfg["drvfs_prefix_regex"],
        )
    assert exc_drv.value.code == "DRVFS_ACTIVE_KIT_FORBIDDEN"

    # Bypass flag on read-only kit refused
    cfg_bad = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    cfg_bad["adapters"]["cc"]["readonly_argv"].append("--dangerously-skip-permissions")
    with pytest.raises(isolated_seat.IsolatedSeatRefusal) as exc_byp:
        isolated_seat.render_seat_launch_plan(
            cfg=cfg_bad, wave_id="w01", seat_id="s01", adapter_id="cc", model_id="m1"
        )
    assert exc_byp.value.code == "BYPASS_ON_READONLY_REFUSED"

    # Parent claiming child tasks prefix refused
    with pytest.raises(isolated_seat.IsolatedSeatRefusal) as exc_lease:
        isolated_seat.render_seat_launch_plan(
            cfg=cfg,
            wave_id="w01",
            seat_id="s01",
            adapter_id="cc",
            model_id="m1",
            owner_session="owner-123",
            parent_claimed_paths=[".scratch/session-state/owner-123/tasks"],
        )
    assert exc_lease.value.code == "RESULT_LEASE_REFUSED"


def test_sealed_kit_and_post_run_verification(tmp_path: Path) -> None:
    cfg = isolated_seat.load_config(CFG_PATH)
    src_in = tmp_path / "source_data.txt"
    src_in.write_text("verified immutable evidence\n", encoding="utf-8")
    kit_dir = tmp_path / "seat-kit"

    manifest = isolated_seat.build_sealed_kit(
        kit_dir=kit_dir,
        charge_text="# Sealed Charge\nAudit inputs/source_data.txt only.\n",
        input_files=[src_in],
        cfg=cfg,
    )
    assert manifest["manifest_sha256"].startswith("sha256:")
    assert (kit_dir / "inputs" / "source_data.txt").is_file()

    # Unedited preimage fails closed
    v_unedited = isolated_seat.verify_isolated_seat_result(
        kit_dir=kit_dir,
        manifest=manifest,
        parent_preimage_status="clean",
        parent_postimage_status="clean",
    )
    assert v_unedited["ok"] is False
    assert {v["code"] for v in v_unedited["violations"]} == {"ANSWER_UNEDITED_PREIMAGE"}

    # Edit answer cleanly -> passes
    (kit_dir / "task_result.md").write_text("# Verified Findings\nAll checks passed.\n", encoding="utf-8")
    v_ok = isolated_seat.verify_isolated_seat_result(
        kit_dir=kit_dir,
        manifest=manifest,
        parent_preimage_status="clean",
        parent_postimage_status="clean",
        live_tmux_sessions=["srv-cockpit"],
        session_name="seat-w01--s01",
    )
    assert v_ok["ok"] is True

    # Parent contamination + orphan session detected
    v_bad = isolated_seat.verify_isolated_seat_result(
        kit_dir=kit_dir,
        manifest=manifest,
        parent_preimage_status="clean",
        parent_postimage_status="M README.md",
        live_tmux_sessions=["seat-w01--s01"],
        session_name="seat-w01--s01",
    )
    assert v_bad["ok"] is False
    assert {"PARENT_TREE_CONTAMINATED", "ORPHAN_SESSION_REMAINING"}.issubset(
        {v["code"] for v in v_bad["violations"]}
    )

    # Mutating a read-only input is caught
    ro = kit_dir / "inputs" / "source_data.txt"
    if os.name != "nt":
        os.chmod(ro, 0o600)
    ro.write_text("tampered\n", encoding="utf-8")
    v_mut = isolated_seat.verify_isolated_seat_result(
        kit_dir=kit_dir,
        manifest=manifest,
        parent_preimage_status="clean",
        parent_postimage_status="clean",
    )
    assert "KIT_INPUT_MUTATED" in {v["code"] for v in v_mut["violations"]}


def test_forbidden_marker_and_two_adapter_three_family_routing(tmp_path: Path, capsys) -> None:
    cfg = isolated_seat.load_config(CFG_PATH)
    secret = tmp_path / ".env"
    secret.write_text("TOKEN=1\n", encoding="utf-8")
    with pytest.raises(isolated_seat.IsolatedSeatRefusal) as exc_sec:
        isolated_seat.build_sealed_kit(
            kit_dir=tmp_path / "kbad",
            charge_text="# Charge",
            input_files=[secret],
            cfg=cfg,
        )
    assert exc_sec.value.code == "KIT_FORBIDDEN_MARKER"

    # Two CLI binaries (cc + multi-family kiro) hosting 3 model families achieve full_cross_family!
    inv_path = tmp_path / "inv.json"
    inv_path.write_text(json.dumps([
        {"adapter_id": "cc", "model_family": "family-alpha", "model_id": "alpha-1"},
        {"adapter_id": "kiro", "model_family": "family-beta", "model_id": "beta-1"},
        {"adapter_id": "kiro", "model_family": "family-gamma", "model_id": "gamma-1"},
    ]), encoding="utf-8")
    rc = cli.main(["isolated-seat", "--config-json", str(CFG_PATH), "route-inventory", "--inventory-json", str(inv_path)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["routing"]["coverage_grade"] == "full_cross_family"
    assert out["routing"]["distinct_adapters"] == 2
    assert out["routing"]["distinct_families"] == 3


def test_cli_seal_kit_emit_runner_and_verify_result_roundtrip(tmp_path: Path, capsys) -> None:
    charge = tmp_path / "charge.md"
    charge.write_text("# Audit\nInspect inputs/doc.txt.\n", encoding="utf-8")
    doc = tmp_path / "doc.txt"
    doc.write_text("immutable body\n", encoding="utf-8")
    kit_dir = tmp_path / "kit01"
    runner_sh = tmp_path / "run_seat.sh"

    assert cli.main([
        "isolated-seat", "--config-json", str(CFG_PATH),
        "seal-kit", "--kit-dir", str(kit_dir),
        "--charge-file", str(charge), "--input-file", str(doc),
    ]) == 0
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["manifest_sha256"].startswith("sha256:")

    assert cli.main([
        "isolated-seat", "--config-json", str(CFG_PATH),
        "plan-launch", "--wave-id", "w02", "--seat-id", "s01",
        "--adapter", "cc", "--model", "family-a-1",
        "--emit-runner-script", str(runner_sh),
    ]) == 0
    capsys.readouterr()
    assert runner_sh.is_file() and "remain-on-exit off" in runner_sh.read_text(encoding="utf-8")

    # Edit answer and verify-result via CLI
    (kit_dir / "task_result.md").write_text("# Findings\nVerified.\n", encoding="utf-8")
    assert cli.main([
        "isolated-seat", "--config-json", str(CFG_PATH),
        "verify-result", "--kit-dir", str(kit_dir),
        "--manifest", str(kit_dir / "kit_manifest.json"),
        "--parent-preimage", "clean", "--parent-postimage", "clean",
        "--session-name", "seat-w02--s01",
    ]) == 0
    ver = json.loads(capsys.readouterr().out)
    assert ver["ok"] is True
