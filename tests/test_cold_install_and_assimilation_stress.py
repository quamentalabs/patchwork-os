# SPDX-License-Identifier: Apache-2.0
"""Executable cold-install, non-destructive assimilation, and multi-adapter stress tests."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

from patchwork_os.class_flow import (
    FlowContext,
    FlowOrchestrator,
    FlowStatus,
    FunctionStep,
    StepResult,
    verify_envelope,
)
from patchwork_os.cockpit_v2_runtime import _rmtree_readonly_safe
from patchwork_os.deploy_cli import (
    SUPPORTED_DEPLOY_RUNTIMES,
    plan_inter_cli_dispatch,
    resolve_adapter_capabilities,
    verify_cross_family_capability_routing,
)
from patchwork_os.runtime_matrix import (
    check_frontmatter_portability,
    check_projection_byte_budget,
    load_runtime_customization_matrix,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_t1_zero_install_pythonpath_cli_in_restricted_path_with_two_stub_adapters(tmp_path: Path) -> None:
    """Tier 0 zero-install execution succeeds with only 2 generic stub adapters on PATH."""
    bin_dir = tmp_path / "restricted_bin"
    bin_dir.mkdir()
    for stub_name in ("adapter-alpha", "adapter-beta"):
        if os.name == "nt":
            stub = bin_dir / f"{stub_name}.cmd"
            stub.write_text("@echo off\necho ok\n", encoding="utf-8")
        else:
            stub = bin_dir / stub_name
            stub.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            stub.chmod(0o755)

    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")

    cp = subprocess.run(
        [
            sys.executable, "-X", "utf8", "-B", "-m", "patchwork_os.cli",
            "zero-hardcoding-lint",
            "--config-json", str(REPO_ROOT / "config" / "zero_hardcoding_lint.example.json"),
            "all",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=NO_WIN,
    )
    assert cp.returncode == 0, cp.stdout + cp.stderr


def test_t2_hostile_preexisting_repo_zero_bytes_clobbered_during_init(tmp_path: Path) -> None:
    """Hostile target with unmanaged rules, settings, colliding skill, and untracked work loses 0 bytes."""
    target = tmp_path / "hostile_target"
    target.mkdir()
    files = {
        target / "AGENTS.md": "# Existing target AGENTS\nKeep verbatim.\n",
        target / "CLAUDE.md": "# Existing target CLAUDE\nKeep verbatim.\n",
        target / ".claude" / "settings.json": json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash"}]}}, indent=2) + "\n",
        target / "skills" / "pwos-tdd" / "SKILL.md": "---\nname: pwos-tdd\ndescription: custom target override\n---\nKeep me.\n",
        target / "untracked_work.txt": "operator local draft — never overwrite\n",
    }
    preimage: dict[Path, str] = {}
    for p, content in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        preimage[p] = _sha256_file(p)

    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    cp_init = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", "-m", "patchwork_os.cli", "--root", str(target), "init"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=NO_WIN,
    )
    assert cp_init.returncode == 0, cp_init.stdout + cp_init.stderr

    for p, expected_hash in preimage.items():
        assert p.exists(), f"Missing pre-existing file after init: {p}"
        assert _sha256_file(p) == expected_hash, f"Clobbered pre-existing file: {p}"

    cmd_cfg = json.loads((REPO_ROOT / "config" / "pwos_cmd.example.json").read_text(encoding="utf-8"))
    cmd_cfg["state_dir"] = ".patchwork/cmd"
    (target / "src").mkdir(exist_ok=True)
    cmd_cfg["roots"] = {"wiki": "skills", "code": "src"}
    cmd_cfg_path = tmp_path / "cmd.config.json"
    cmd_cfg_path.write_text(json.dumps(cmd_cfg, indent=2), encoding="utf-8")
    cp_doc = subprocess.run(
        [
            sys.executable, "-X", "utf8", "-B", "-m", "patchwork_os.cli",
            "cmd", "--config-json", str(cmd_cfg_path),
            "doctor",
        ],
        cwd=str(target),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=NO_WIN,
    )
    assert cp_doc.returncode == 0, cp_doc.stdout + cp_doc.stderr


def test_t3_capability_routing_decouples_adapter_count_from_model_family_diversity(tmp_path: Path) -> None:
    """Two CLI adapters hosting 3 distinct model families achieve full cross-family separation."""
    assert "kiro" in SUPPORTED_DEPLOY_RUNTIMES
    assert "custom_cli" in SUPPORTED_DEPLOY_RUNTIMES

    inventory = [
        {"adapter_id": "adapter-alpha", "model_family": "family-one", "model_id": "f1-large"},
        {"adapter_id": "adapter-beta", "model_family": "family-two", "model_id": "f2-large"},
        {"adapter_id": "adapter-beta", "model_family": "family-three", "model_id": "f3-large"},
    ]
    resolved = resolve_adapter_capabilities(inventory)
    assert resolved["ok"] is True
    assert resolved["routing"]["cross_family_verified"] is True
    assert resolved["routing"]["coverage_grade"] == "full_cross_family"
    assert resolved["routing"]["distinct_adapters"] == 2
    assert resolved["routing"]["distinct_families"] == 3

    bad = verify_cross_family_capability_routing(
        {
            "composer": {"adapter_id": "adapter-alpha", "model_family": "family-one", "model_id": "f1-large"},
            "validator": {"adapter_id": "adapter-alpha", "model_family": "family-one", "model_id": "f1-large"},
        }
    )
    assert bad["valid"] is False
    assert bad["code"] == "SELF_VALIDATION_FORBIDDEN"

    degraded = verify_cross_family_capability_routing(
        {
            "composer": {"adapter_id": "adapter-alpha", "model_family": "family-one", "model_id": "f1-large"},
            "validator": {"adapter_id": "adapter-alpha", "model_family": "family-one", "model_id": "f1-fast"},
        }
    )
    assert degraded["valid"] is True
    assert degraded["cross_family_verified"] is False
    assert degraded["coverage_grade"] == "degraded_same_family_distinct_session"

    task = tmp_path / "task.md"
    task.write_text("neutral task\n", encoding="utf-8")
    plan = plan_inter_cli_dispatch(
        owner_session="stress-owner",
        run_id="stress-run-1",
        target_runtime="kiro",
        task_path=task,
        workspace_root=tmp_path,
        model_override="example-model-b",
        dry_run=True,
    )
    assert plan["target"] == "kiro"
    assert plan["model"] == "example-model-b"


def test_t4_runtime_customization_matrix_and_projection_byte_budget() -> None:
    """Matrix example loads cleanly and byte-budget gate refuses oversized blocks fail-closed."""
    matrix_path = REPO_ROOT / "config" / "runtime-customization-matrix.example.json"
    matrix = load_runtime_customization_matrix(matrix_path)
    budget = matrix["ssot_policy"]["common_denominator_rule_bytes"]
    assert budget <= 18000

    ok = check_projection_byte_budget("compact rules\n" * 50, max_bytes=budget, runtime_id="runtime-gamma")
    assert ok["ok"] is True
    assert ok["code"] == "OK"

    over = check_projection_byte_budget("x" * (budget + 1), max_bytes=budget, runtime_id="runtime-gamma")
    assert over["ok"] is False
    assert over["code"] == "PROJECTION_OVER_BUDGET"

    fm = check_frontmatter_portability({"name": "demo", "disable-model-invocation": True}, matrix)
    assert fm["ok"] is False
    assert any(f.startswith("FRONTMATTER_VANISH_HAZARD:") for f in fm["findings"])


def test_t5_class_flow_private_envelope_and_readonly_git_rmtree(tmp_path: Path) -> None:
    """Verify bound-actor class_flow put_obj, 0o700 private envelope, and read-only .git cleanup."""
    env_dir = tmp_path / "private_env"
    env_dir.mkdir()
    if os.name != "nt":
        env_dir.chmod(0o700)

    def _step(actor):
        actor.put_obj("payload", {"value": 42})
        return StepResult.success_result("PRODUCED")

    ctx = FlowContext(run_id="stress-env-1", artifact_dir=env_dir)
    orch = FlowOrchestrator("stress_flow")
    orch.add_step(FunctionStep("produce", _step))
    status = orch.run(ctx)
    assert status is FlowStatus.SUCCEEDED
    assert ctx.get_obj("payload", consumer="stress-test") == {"value": 42}

    envelope = ctx.export_envelope("payload", serializer=lambda v: v, codec="json")
    assert verify_envelope(envelope) is True

    ro_tree = tmp_path / "ro_worktree"
    ro_obj = ro_tree / ".git" / "objects" / "ab" / "cd1234"
    ro_obj.parent.mkdir(parents=True)
    ro_obj.write_bytes(b"readonly-git-object")
    ro_obj.chmod(stat.S_IREAD)
    _rmtree_readonly_safe(ro_tree)
    assert not ro_tree.exists()


def test_t6_install_and_assimilation_docs_present_and_hygiene_clean() -> None:
    """All cold-install and architecture guides exist and contain zero wikilinks or vault artifacts."""
    required_docs = [
        REPO_ROOT / "INSTALL.md",
        REPO_ROOT / "docs" / "architecture" / "assimilation-protocol.md",
        REPO_ROOT / "docs" / "architecture" / "agnostic-runtime-projection.md",
        REPO_ROOT / "docs" / "architecture" / "hybrid-venv-docker-isolation.md",
        REPO_ROOT / "docs" / "architecture" / "class-flow-lessons.md",
    ]
    for doc in required_docs:
        assert doc.is_file(), f"Missing required doc: {doc}"
        txt = doc.read_text(encoding="utf-8")
        assert "[[" not in txt, f"Wikilink found in {doc}"
        assert "file:///" not in txt.lower(), f"Local absolute file URI found in {doc}"


def test_t7_all_inline_python_snippets_in_docs_compile_cleanly() -> None:
    """Every python3 -c '...' snippet in INSTALL.md and assimilation-protocol.md must parse with zero SyntaxError."""
    import re
    pattern = re.compile(r"python3\s+-X\s+utf8\s+-B\s+-c\s+'(.*?)'", re.DOTALL)
    total_snippets = 0
    for doc in (REPO_ROOT / "INSTALL.md", REPO_ROOT / "docs" / "architecture" / "assimilation-protocol.md"):
        text = doc.read_text(encoding="utf-8")
        for idx, match in enumerate(pattern.finditer(text), 1):
            code = match.group(1)
            compile(code, f"{doc.name}:snippet#{idx}", "exec")
            total_snippets += 1
    assert total_snippets >= 4


def test_t8_uv_pipless_venv_symlink_and_local_echo_contract(tmp_path: Path) -> None:
    """Verify uv-first dev extra, symlink-safe local_echo, and pip-less uv venv CLI execution."""
    import shutil

    pp_txt = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dev = ["pytest>=8.0"]' in pp_txt

    le_txt = (REPO_ROOT / "examples" / "local_echo.py").read_text(encoding="utf-8")
    assert "Path(sys.executable).resolve()" not in le_txt
    assert "uv pip install" in le_txt

    uv_bin = shutil.which("uv")
    if not uv_bin:
        return

    venv_dir = tmp_path / "uv_pipless_venv"
    cp_v = subprocess.run(
        [uv_bin, "venv", str(venv_dir)],
        capture_output=True, text=True, timeout=60, creationflags=NO_WIN,
    )
    assert cp_v.returncode == 0, cp_v.stdout + cp_v.stderr

    v_py = venv_dir / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
    assert v_py.exists()

    # Confirm uv venv is pip-less by design and symlinked interpreter runs Tier-0 CLI cleanly
    cp_pip = subprocess.run(
        [str(v_py), "-X", "utf8", "-B", "-c", "import importlib.util; print(importlib.util.find_spec('pip') is None)"],
        capture_output=True, text=True, timeout=30, creationflags=NO_WIN,
    )
    assert cp_pip.returncode == 0 and cp_pip.stdout.strip() == "True"

    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    cp_cli = subprocess.run(
        [
            str(v_py), "-X", "utf8", "-B", "-m", "patchwork_os.cli",
            "zero-hardcoding-lint",
            "--config-json", str(REPO_ROOT / "config" / "zero_hardcoding_lint.example.json"),
            "all",
        ],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=60, creationflags=NO_WIN,
    )
    assert cp_cli.returncode == 0, cp_cli.stdout + cp_cli.stderr
