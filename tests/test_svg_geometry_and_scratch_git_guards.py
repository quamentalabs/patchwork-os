# SPDX-License-Identifier: Apache-2.0
"""Regression & adversarial tests for SVG geometry lower-bound lint and nested-scratch git parent-walk guard."""
from __future__ import annotations

import os
from pathlib import Path
import pytest

from patchwork_os.artifact_renderer import check_svg_geometry, lint_html
from patchwork_os.fs_safety import check_nested_scratch_git_parent_walk


def test_svg_geometry_detects_text_box_overflow_and_viewbox_clip():
    bad_html = """<!doctype html><html><body>
    <svg viewBox="0 0 300 120">
      <rect x="20" y="20" width="120" height="40"/>
      <text x="80" y="42" text-anchor="middle" font-size="14" font-family="monospace">
        this_is_a_very_long_monospaced_label_that_overflows_120px_box
      </text>
      <text x="270" y="95" text-anchor="start" font-size="14" font-family="sans-serif">
        clipped_outside_viewbox_300px
      </text>
    </svg></body></html>"""
    findings = check_svg_geometry(bad_html)
    codes = {f["code"] for f in findings}
    assert "SVG_TEXT_OVERFLOW_BOX" in codes
    assert "SVG_TEXT_VIEWBOX_CLIP" in codes


def test_svg_geometry_passes_well_fitted_box_and_official_pwos_guide():
    good_html = """<!doctype html><html><body>
    <svg viewBox="0 0 400 120">
      <rect x="20" y="20" width="220" height="40"/>
      <text x="130" y="44" text-anchor="middle" font-size="12" font-family="sans-serif">
        Fits Cleanly
      </text>
    </svg></body></html>"""
    assert check_svg_geometry(good_html) == []

    guide = Path(__file__).resolve().parents[1] / "docs" / "guides" / "patchwork-os-install-and-architecture-guide.html"
    assert guide.is_file()
    guide_findings = check_svg_geometry(guide.read_text(encoding="utf-8"))
    assert guide_findings == [], f"Unexpected SVG findings in official guide: {guide_findings[:3]}"


def test_nested_scratch_git_parent_walk_refuses_uninitialized_scratch(tmp_path: Path):
    repo = tmp_path / "host_repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    scratch = repo / ".scratch" / "sandbox"
    scratch.mkdir(parents=True)

    # Direct -C mutating checkout -> REFUSED
    r1 = check_nested_scratch_git_parent_walk(f"git -C {scratch.as_posix()} checkout -- .", cwd=repo)
    assert not r1["allowed"] and r1["code"] == "NESTED_SCRATCH_GIT_PARENT_WALK_REFUSED"

    # Wrapped in bash -c -> REFUSED
    r2 = check_nested_scratch_git_parent_walk(f'bash -lc "cd {scratch.as_posix()} && git reset --hard HEAD"', cwd=repo)
    assert not r2["allowed"] and r2["code"] == "NESTED_SCRATCH_GIT_PARENT_WALK_REFUSED"

    # Explicit --git-dir pointing to parent repo .git -> REFUSED
    r3 = check_nested_scratch_git_parent_walk(
        f"git --git-dir {(repo / '.git').as_posix()} --work-tree {scratch.as_posix()} clean -fdx",
        cwd=repo,
    )
    assert not r3["allowed"] and r3["code"] == "NESTED_SCRATCH_GIT_PARENT_WALK_REFUSED"

    # Read-only git status inside scratch -> ALLOWED
    r_ro = check_nested_scratch_git_parent_walk(f"git -C {scratch.as_posix()} status", cwd=repo)
    assert r_ro["allowed"] is True


def test_nested_scratch_git_parent_walk_allows_safe_local_git_and_refuses_symlink_escape(tmp_path: Path):
    repo = tmp_path / "host_repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    # Local initialized repo strictly inside .scratch -> ALLOWED
    local_sub = repo / ".scratch" / "isolated_repo"
    (local_sub / ".git").mkdir(parents=True)
    (local_sub / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    r_ok = check_nested_scratch_git_parent_walk(f"git -C {local_sub.as_posix()} checkout -b feat", cwd=repo)
    assert r_ok["allowed"] is True

    # .git gitdir file pointing outside .scratch to parent repo .git -> REFUSED
    sneaky = repo / ".scratch" / "sneaky_ptr"
    sneaky.mkdir(parents=True)
    (sneaky / ".git").write_text(f"gitdir: {(repo / '.git').as_posix()}\n", encoding="utf-8")
    r_sneaky = check_nested_scratch_git_parent_walk(f"git -C {sneaky.as_posix()} reset --hard", cwd=repo)
    assert not r_sneaky["allowed"] and r_sneaky["code"] == "NESTED_SCRATCH_GIT_PARENT_WALK_REFUSED"
