# SPDX-License-Identifier: Apache-2.0
"""Tests for clean-room wt_interactive + Session-0 headless fallback native launcher."""
from __future__ import annotations

from pathlib import Path
import pytest

from patchwork_os import native_interactive_launcher as nil


SAMPLE_SPEC = {
    "subcommand_interactive": [],
    "subcommand_headless": [],
    "flag_translation": {
        "yolo": ["--dangerously-skip-permissions"],
        "auto": ["--sandbox", "workspace-write", "--ask-for-approval", "never"],
        "model_flag": "--model",
        "effort_flag_candidates": ["--effort", "--reasoning-effort"],
        "headless_prompt_args": ["--print"],
        "interactive_prompt_mode": "flag:-i",
    },
    "default_effort_choices": ["low", "medium", "high", "xhigh"],
}


def test_wt_interactive_is_default_in_gui_session_and_falls_back_in_session0() -> None:
    gui_plan = nil.plan_native_launch(
        runtime="agy",
        binary="agy-bin",
        runtime_spec=SAMPLE_SPEC,
        help_flags=["--effort", "--dangerously-skip-permissions"],
        help_text="Reasoning effort (low|medium|high|xhigh|max)",
        yolo=True,
        effort="xhigh",
        prompt_text="resume brief",
        passthrough=["--extra-flag"],
        session_info={"os": "windows", "session_id": 1, "gui_available": True, "terminal_bin": "wt.exe"},
        cwd=Path("."),
    )
    assert gui_plan["launch_mode"] == "wt_interactive"
    assert gui_plan["headless_fallback_used"] is False
    assert gui_plan["wrapper_argv"][:3] == ["wt.exe", "-w", "0"]
    assert "--dangerously-skip-permissions" in gui_plan["inner_argv"]
    assert ["-i", "resume brief"] == gui_plan["inner_argv"][-2:]
    assert "--extra-flag" in gui_plan["inner_argv"]

    s0_plan = nil.plan_native_launch(
        runtime="agy",
        binary="agy-bin",
        runtime_spec=SAMPLE_SPEC,
        help_flags=["--effort"],
        yolo=True,
        effort="high",
        prompt_text="resume brief",
        session_info={"os": "windows", "session_id": 0, "gui_available": False, "terminal_bin": None},
    )
    assert s0_plan["launch_mode"] == "headless_session0_fallback"
    assert s0_plan["headless_fallback_used"] is True
    assert "--print" in s0_plan["inner_argv"]


def test_dynamic_effort_flag_selection_and_invalid_effort_refusal() -> None:
    legacy_plan = nil.plan_native_launch(
        runtime="muse",
        binary="muse-bin",
        runtime_spec=SAMPLE_SPEC,
        help_flags=["--reasoning-effort"],
        help_text="Meta reasoning effort: low|medium|high|xhigh|ultra",
        effort="ultra",
        session_info={"os": "linux", "gui_available": True, "terminal_bin": "tmux"},
    )
    assert legacy_plan["launch_mode"] == "linux_tmux_interactive"
    assert ["--reasoning-effort", "ultra"] == legacy_plan["inner_argv"][-2:]

    with pytest.raises(nil.LauncherContractError) as exc:
        nil.plan_native_launch(
            runtime="muse",
            binary="muse-bin",
            runtime_spec=SAMPLE_SPEC,
            help_flags=["--effort"],
            effort="bogus_effort",
            session_info={"os": "linux", "gui_available": True, "terminal_bin": "tmux"},
        )
    assert exc.value.code == "UNSUPPORTED_EFFORT"
