# SPDX-License-Identifier: Apache-2.0
"""Tests for clean-room drag-and-drop modular Cockpit template generator (canonical 5-zone default)."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from patchwork_os import template_generator as tg
from patchwork_os.config_loader import ConfigRefusal

REPO_ROOT = Path(__file__).resolve().parents[1]
CFG_PATH = REPO_ROOT / "config" / "template_generator.example.json"


def test_load_and_validate_default_5zone_layout() -> None:
    cfg = tg.load_config(CFG_PATH)
    res = tg.validate_layout(cfg, cfg)
    assert res["ok"] is True
    assert res["group_count"] == 7
    assert cfg["default_layout_preset"] == "cockpit_5zone_canonical"
    assert "runtime_launch_reap" in {g["id"] for g in res["feature_groups"]}
    assert set(res["zones_used"]) == {
        "top_hud",
        "left_rail",
        "center_canvas",
        "right_workbench",
        "bottom_quarry",
    }
    by_id = {g["id"]: g["zone"] for g in res["feature_groups"]}
    assert by_id["top_hud_bar"] == "top_hud"
    assert by_id["explorer_rail"] == "left_rail"
    assert by_id["node_detail_popup"] == "center_canvas"
    assert by_id["runtime_launch_reap"] == "right_workbench"
    assert by_id["roi_selector"] == "bottom_quarry"
    assert set(cfg["runtime_launch_catalog"]["families"]) == {"claude", "codex", "agy", "kiro", "muse"}
    assert "wsl-pty-bridge" in cfg["runtime_launch_catalog"]["transports"]


def test_refuses_locked_key_override_unknown_key_and_invalid_zone(capsys) -> None:
    with pytest.raises(ConfigRefusal) as exc_lock:
        tg.load_config(CFG_PATH, None, ["forbid_external_network_assets=false"])
    assert exc_lock.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"

    assert tg.main(["--config-json", str(CFG_PATH), "--set", "unknown_typo=1", "list-groups"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "UNKNOWN_SCHEMA_KEY"

    assert tg.main(["list-groups"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "CONFIG_REQUIRED"

    cfg = tg.load_config(CFG_PATH)
    bad_layout = {"feature_groups": [{"id": "roi_selector", "zone": "illegal_zone"}]}
    with pytest.raises(tg.TemplateGeneratorError, match="LAYOUT_ZONE_INVALID"):
        tg.validate_layout(cfg, bad_layout)


def test_render_html_has_5zone_starmap_pty_quarry_drag_drop_and_zero_leaks(tmp_path: Path) -> None:
    out_file = tmp_path / "studio.html"
    rc = tg.main(["--config-json", str(CFG_PATH), "render", "--out", str(out_file)])
    assert rc == 0
    text = out_file.read_text(encoding="utf-8")
    for marker in (
        'draggable', 'dragstart', 'dragover', 'drop', 'Move Zone', 'aria-expanded',
        'btn-expand-all', 'btn-collapse-all', 'node-detail-modal', 'export-json', '<svg',
        'pty-btn-launch', 'pty-btn-control', 'pty-btn-reap', 'pty-terminal-log',
        'zero-cdn-ansi-pty', 'wsl-pty-bridge', 'End & Reap',
        'now-ring-inspector', 'quarry-toggle-radar', 'POLARIS: Hot Context Hub',
        'grid-template-columns: 270px minmax(440px, 1fr) 395px',
    ):
        assert marker in text
    assert "innerHTML" not in text
    scrubbed = text.replace("http://www.w3.org/2000/svg", "")
    for forbidden in ("192.168.", "wonsuk", "Aurgenta", "801073230", "266232705", "620498873", "http://", "https://"):
        assert forbidden not in scrubbed
