# SPDX-License-Identifier: Apache-2.0
"""Verify the canonical 5-zone pwos-cmd reference HTML matches template_generator byte-for-byte and is clean-room."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from patchwork_os.artifact_engine import CleanRoomLeakScanner
from patchwork_os.template_generator import load_config, render_html, validate_layout

REPO_ROOT = Path(__file__).resolve().parents[1]
CFG_PATH = REPO_ROOT / "config" / "template_generator.example.json"
REF_HTML = REPO_ROOT / "examples" / "pwos_cmd" / "canonical_5zone_cockpit_reference.html"
REF_RUNNER = REPO_ROOT / "examples" / "pwos_cmd" / "run_5zone_template_reference.py"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_canonical_5zone_pwos_cmd_reference_matches_generator_and_cleanroom() -> None:
    assert REF_HTML.is_file(), f"missing canonical reference: {REF_HTML}"
    cfg = load_config(CFG_PATH)
    layout = validate_layout(cfg, cfg)
    assert layout["zones_used"] == [
        "bottom_quarry", "center_canvas", "left_rail", "right_workbench", "top_hud",
    ]
    regenerated = render_html(cfg, cfg)
    on_disk = REF_HTML.read_text(encoding="utf-8")
    assert on_disk.replace("\r\n", "\n") == regenerated.replace("\r\n", "\n")
    with CleanRoomLeakScanner("CmdRefTestScan", config={"forbidden_posix_roots": ["home", "Users", "mnt", "srv"]}) as scn:
        assert scn.scan_text(on_disk, pointer=REF_HTML.name)["ok"] is True


def test_run_5zone_template_reference_script_passes() -> None:
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", str(REF_RUNNER)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        shell=False,
        creationflags=NO_WINDOW,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    receipt = json.loads(proc.stdout)
    assert receipt["ok"] is True and receipt["byte_identical"] is True
