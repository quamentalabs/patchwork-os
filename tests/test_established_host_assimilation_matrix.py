# SPDX-License-Identifier: Apache-2.0
"""Isolated 12-Archetype Established-System (Brownfield B1-B12) Stress & Migration Suite.

Exercises realistic pre-existing systems of varying maturity inside isolated `tmp_path`
sandboxes across both POSIX and Windows without mutating the repository or host environment.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from patchwork_os import isolated_seat, learn_engine

REPO_ROOT = Path(__file__).resolve().parents[1]
CFG_SEAT = REPO_ROOT / "config" / "isolated_seat.example.json"
CFG_LEARN = REPO_ROOT / "config" / "learn_engine.example.json"
CFG_ZHL = REPO_ROOT / "config" / "zero_hardcoding_lint.example.json"
CFG_CMD = REPO_ROOT / "config" / "pwos_cmd.example.json"
NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_pwos(args: list[str], cwd: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-B", "-m", "patchwork_os", *args],
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        shell=False,
        creationflags=NO_WIN,
        timeout=60,
    )


def _git_init(repo: Path) -> None:
    for cmd in (
        ["git", "init", "-q", "-b", "main"],
        ["git", "config", "user.name", "Brownfield Tester"],
        ["git", "config", "user.email", "tester@example.local"],
    ):
        subprocess.run(cmd, cwd=str(repo), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)


def test_b1_minimal_script_repo_zero_clobber(tmp_path: Path) -> None:
    repo = tmp_path / "b1_minimal"
    repo.mkdir()
    _git_init(repo)
    (repo / "AGENTS.md").write_text("# Existing Team Agents\nDo not modify.\n", encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "build.py").write_text("print('legacy')\n", encoding="utf-8")
    h_agents = _sha(repo / "AGENTS.md")
    h_build = _sha(repo / "scripts" / "build.py")

    r_init = _run_pwos(["--root", str(repo), "init"], cwd=repo)
    r_doc = _run_pwos(["--root", str(repo), "doctor"], cwd=repo)
    assert r_init.returncode == 0
    assert r_doc.returncode == 0
    assert _sha(repo / "AGENTS.md") == h_agents
    assert _sha(repo / "scripts" / "build.py") == h_build
    assert (repo / ".patchwork" / "config.json").is_file()


def test_b2_claude_heavy_repo_preserves_hooks_and_enforces_18kb_budget(tmp_path: Path) -> None:
    repo = tmp_path / "b2_claude_heavy"
    (repo / ".claude" / "skills" / "pwos-verify").mkdir(parents=True)
    settings = repo / ".claude" / "settings.json"
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "command": "team_guard.py"}]}}, indent=2), encoding="utf-8")
    custom_skill = repo / ".claude" / "skills" / "pwos-verify" / "SKILL.md"
    custom_skill.write_text("---\nname: pwos-verify\ndescription: Custom host skill\n---\nKEEP\n", encoding="utf-8")
    oversized = repo / "CLAUDE.md"
    oversized.write_text("# Rules\n" + ("A" * 19000) + "\n", encoding="utf-8")

    h_settings, h_skill = _sha(settings), _sha(custom_skill)
    assert _run_pwos(["--root", str(repo), "init"], cwd=repo).returncode == 0
    assert _sha(settings) == h_settings
    assert _sha(custom_skill) == h_skill

    cfg = learn_engine.load_config(CFG_LEARN)
    cfg["proposal_id"] = "b2-budget-check"
    cfg["candidates"] = [{
        "id": "r1",
        "kind": "rule",
        "target_path": "CLAUDE.md",
        "summary": "oversized rule projection",
        "content": oversized.read_text(encoding="utf-8"),
        "evidence_ids": ["ev-b2"],
    }]
    prop = learn_engine.evaluate_proposal(cfg)
    assert prop["status"] == "refused"
    assert "PROJECTION_OVER_BUDGET" in {v["code"] for v in prop["violations"]}


def test_b3_kiro_multifamily_two_binary_host_routes_cross_family_and_refuses_auto(tmp_path: Path) -> None:
    repo = tmp_path / "b3_kiro_host"
    (repo / ".kiro" / "steering").mkdir(parents=True)
    steer = repo / ".kiro" / "steering" / "team.md"
    steer.write_text("# Team Steering\n", encoding="utf-8")
    h_steer = _sha(steer)

    inv = repo / "inventory.json"
    inv.write_text(json.dumps([
        {"adapter_id": "cc", "model_family": "fam-a", "model_id": "a-1"},
        {"adapter_id": "kiro", "model_family": "fam-b", "model_id": "b-1"},
        {"adapter_id": "kiro", "model_family": "fam-c", "model_id": "c-1"},
    ]), encoding="utf-8")

    r_route = _run_pwos(["isolated-seat", "--config-json", str(CFG_SEAT), "route-inventory", "--inventory-json", str(inv)], cwd=repo)
    assert r_route.returncode == 0, r_route.stderr
    data = json.loads(r_route.stdout)
    assert data["routing"]["coverage_grade"] == "full_cross_family"
    assert data["routing"]["distinct_adapters"] == 2
    assert data["routing"]["distinct_families"] == 3

    r_auto = _run_pwos(["isolated-seat", "--config-json", str(CFG_SEAT), "plan-launch", "--adapter", "kiro", "--model", "auto"], cwd=repo)
    assert r_auto.returncode == 2
    assert "MODEL_EXPLICIT_REQUIRED" in r_auto.stderr
    assert _sha(steer) == h_steer


def test_b4_legacy_multiruntime_drift_catches_sprawl_and_vanish_frontmatter(tmp_path: Path) -> None:
    repo = tmp_path / "b4_drift"
    (repo / "scripts" / "hooks").mkdir(parents=True)
    (repo / ".claude" / "helpers").mkdir(parents=True)
    (repo / "src" / "patchwork_os").mkdir(parents=True)
    (repo / "scripts" / "hooks" / "claude_guard.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "scripts" / "hooks" / "codex_guard.py").write_text("x = 2\n", encoding="utf-8")
    (repo / ".claude" / "helpers" / "helper.py").write_text("x = 3\n", encoding="utf-8")
    (repo / "src" / "patchwork_os" / "sample.py").write_text("x = 4\n", encoding="utf-8")

    r_zhl = _run_pwos(["zero-hardcoding-lint", "--config-json", str(CFG_ZHL), "--set", f"repo_root={repo.as_posix()}", "all"], cwd=repo)
    assert r_zhl.returncode != 0
    report = json.loads(r_zhl.stdout)
    sprawl_rep = [r for r in report["reports"] if r["check"] == "hook-sprawl"][0]
    assert sprawl_rep["finding_count"] >= 1
    assert sprawl_rep["findings"][0]["code"] == "HS001_RUNTIME_PREFIXED_DUPLICATE"
    assert len(sprawl_rep["findings"][0]["paths"]) == 2

    cfg = learn_engine.load_config(CFG_LEARN)
    cfg["proposal_id"] = "b4-vanish-check"
    cfg["candidates"] = [{
        "id": "s1",
        "kind": "skill",
        "target_path": "skills/demo/SKILL.md",
        "summary": "vanish hazard",
        "content": "---\nname: demo\ndisable-model-invocation: true\n---\n",
        "evidence_ids": ["ev-b4"],
    }]
    prop = learn_engine.evaluate_proposal(cfg)
    assert "FRONTMATTER_VANISH_HAZARD" in {v["code"] for v in prop["violations"]}


def test_b5_existing_monorepo_coexists_with_zero_pyproject_mutation(tmp_path: Path) -> None:
    repo = tmp_path / "b5_monorepo"
    (repo / "src" / "host_pkg").mkdir(parents=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "host-pkg"\nversion = "1.2.3"\n', encoding="utf-8")
    (repo / "src" / "host_pkg" / "__init__.py").write_text('VERSION = "1.2.3"\n', encoding="utf-8")
    h_pyp = _sha(repo / "pyproject.toml")

    r_learn = _run_pwos(["learn", "--config-json", str(CFG_LEARN), "contract"], cwd=repo)
    assert r_learn.returncode == 0
    assert json.loads(r_learn.stdout)["ok"] is True
    assert _sha(repo / "pyproject.toml") == h_pyp


def test_b6_proxy_polluted_host_runs_local_echo_and_strips_seat_env(tmp_path: Path) -> None:
    import shutil

    polluted = {
        "HTTP_PROXY": "http://127.0.0.1:1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "ALL_PROXY": "socks5://127.0.0.1:1",
        "CLAUDECODE": "1",
        "PARENT_SESSION_ID": "parent-999",
    }
    r_plan = _run_pwos(["isolated-seat", "--config-json", str(CFG_SEAT), "plan-launch", "--adapter", "cc", "--model", "m1"], cwd=tmp_path, extra_env=polluted)
    assert r_plan.returncode == 0
    seat_argv = json.loads(r_plan.stdout)["seat_argv"]
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "CLAUDECODE", "PARENT_SESSION_ID"):
        assert var in seat_argv

    # Verify non-editable external venv smoke succeeds under polluted proxies when uv is present
    uv_bin = shutil.which("uv")
    if uv_bin:
        ext_venv = tmp_path / "ext_uv_venv"
        venv_py = ext_venv / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
        subprocess.run([uv_bin, "venv", str(ext_venv), "--python", sys.executable, "--quiet"], stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN, timeout=60)
        subprocess.run([uv_bin, "pip", "install", "--python", str(venv_py), "--no-deps", str(REPO_ROOT), "--quiet"], stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN, timeout=60)
        fresh_ws = tmp_path / "fresh_echo_ws"
        env_clean_path = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env_dirty = {**env_clean_path, **polluted}
        r_echo = subprocess.run(
            [str(venv_py), "-X", "utf8", "-B", str(REPO_ROOT / "examples" / "local_echo.py"), "--workspace", str(fresh_ws)],
            cwd=str(REPO_ROOT), env=env_dirty, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            shell=False, creationflags=NO_WIN, timeout=60,
        )
        assert r_echo.returncode == 0, r_echo.stdout + r_echo.stderr
        # Re-running against an existing workspace fails closed to protect pre-existing files
        r_again = subprocess.run(
            [str(venv_py), "-X", "utf8", "-B", str(REPO_ROOT / "examples" / "local_echo.py"), "--workspace", str(fresh_ws)],
            cwd=str(REPO_ROOT), env=env_dirty, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            shell=False, creationflags=NO_WIN, timeout=60,
        )
        assert r_again.returncode == 2


def test_b7_dirty_git_wip_preserved_and_untracked_env_blocked_from_kit(tmp_path: Path) -> None:
    repo = tmp_path / "b7_dirty"
    repo.mkdir()
    _git_init(repo)
    (repo / "app.py").write_text("v = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=str(repo), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    (repo / "app.py").write_text("v = 2  # dirty WIP\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (repo / "charge.md").write_text("# Audit\n", encoding="utf-8")
    h_wip = _sha(repo / "app.py")
    pre = subprocess.check_output(["git", "status", "--porcelain"], cwd=str(repo), text=True, shell=False, creationflags=NO_WIN)

    r_seal = _run_pwos([
        "isolated-seat", "--config-json", str(CFG_SEAT),
        "seal-kit", "--kit-dir", str(tmp_path / "b7_kit"),
        "--charge-file", str(repo / "charge.md"), "--input-file", str(repo / ".env"),
    ], cwd=repo)
    assert r_seal.returncode == 2
    assert "KIT_FORBIDDEN_MARKER" in r_seal.stderr
    assert _sha(repo / "app.py") == h_wip
    post = subprocess.check_output(["git", "status", "--porcelain"], cwd=str(repo), text=True, shell=False, creationflags=NO_WIN)
    assert pre == post


def test_b8_in_place_upgrade_preserves_team_overlay_and_enforces_security_locks(tmp_path: Path) -> None:
    overlay = tmp_path / "team_overlay.json"
    overlay.write_text(json.dumps({
        "topology": "multi_machine_ssh_wsl",
        "multi_machine_ssh_wsl": {"host_alias": "team-worker-01", "port": 2202},
    }), encoding="utf-8")
    r_ok = _run_pwos([
        "isolated-seat", "--config-json", str(CFG_SEAT), "--input-json", str(overlay),
        "plan-launch", "--adapter", "cc", "--model", "m1",
    ], cwd=tmp_path)
    assert r_ok.returncode == 0
    plan = json.loads(r_ok.stdout)
    assert plan["topology"] == "multi_machine_ssh_wsl"
    assert "team-worker-01" in plan["transport_argv"]

    bad_overlay = tmp_path / "unsafe_overlay.json"
    bad_overlay.write_text(json.dumps({"forbid_parent_repo_access": False}), encoding="utf-8")
    r_bad = _run_pwos(["isolated-seat", "--config-json", str(CFG_SEAT), "--input-json", str(bad_overlay), "contract"], cwd=tmp_path)
    assert r_bad.returncode == 2
    assert "LOCKED_KEY_OVERRIDE_REFUSED" in r_bad.stderr


def test_b9_occupied_port_override_and_protected_tmux_namespace_separation(tmp_path: Path) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    busy_port = sock.getsockname()[1]
    try:
        r_doc = _run_pwos(["cmd", "--config-json", str(CFG_CMD), "--set", f"port={busy_port + 1}", "doctor"], cwd=REPO_ROOT)
        assert r_doc.returncode == 0
    finally:
        sock.close()

    cfg = isolated_seat.load_config(CFG_SEAT)
    ev = tmp_path / "ev.txt"
    ev.write_text("ok\n", encoding="utf-8")
    kit = tmp_path / "b9_kit"
    manifest = isolated_seat.build_sealed_kit(kit_dir=kit, charge_text="# C\n", input_files=[ev], cfg=cfg)
    (kit / "task_result.md").write_text("# Verified\n", encoding="utf-8")

    # Existing srv-*/arena-*/operator-* sessions do NOT falsely fail owned seat closeout
    ok = isolated_seat.verify_isolated_seat_result(
        kit_dir=kit, manifest=manifest, parent_preimage_status="c", parent_postimage_status="c",
        live_tmux_sessions=["srv-api", "arena-work", "operator-main"], session_name="seat-w01--s01",
    )
    assert ok["ok"] is True

    # Owned lingering seat-* session IS caught
    bad = isolated_seat.verify_isolated_seat_result(
        kit_dir=kit, manifest=manifest, parent_preimage_status="c", parent_postimage_status="c",
        live_tmux_sessions=["srv-api", "seat-w01--s01"], session_name="seat-w01--s01",
    )
    assert bad["ok"] is False
    assert "ORPHAN_SESSION_REMAINING" in {v["code"] for v in bad["violations"]}


def test_b10_existing_knowledge_vault_blocks_direct_memory_index_edit(tmp_path: Path) -> None:
    mem_idx = tmp_path / "MEMORY.md"
    mem_idx.write_text("# Existing Index\n- note-a\n", encoding="utf-8")
    h_mem = _sha(mem_idx)

    cfg = learn_engine.load_config(CFG_LEARN)
    cfg["proposal_id"] = "b10-direct-index"
    cfg["candidates"] = [{
        "id": "m1", "kind": "pattern_doc", "target_path": "MEMORY.md",
        "summary": "forbidden direct edit", "content": "# overwrite", "evidence_ids": ["ev-b10"],
    }]
    prop_bad = learn_engine.evaluate_proposal(cfg)
    assert "INDEX_DIRECT_EDIT_FORBIDDEN" in {v["code"] for v in prop_bad["violations"]}

    cfg["proposal_id"] = "b10-spoke-safe"
    cfg["candidates"] = [{
        "id": "m2", "kind": "pattern_doc", "target_path": "docs/architecture/new-lesson.md",
        "summary": "safe spoke doc", "content": "# Safe Lesson\n", "evidence_ids": ["ev-b10"],
    }]
    prop_ok = learn_engine.evaluate_proposal(cfg)
    assert prop_ok["status"] == "ready_for_approval"
    assert prop_ok["mutations_performed"] is False
    assert _sha(mem_idx) == h_mem


def test_b11_windows_wsl_hybrid_drvfs_refusal_crlf_strip_and_mode_a_extractor(tmp_path: Path) -> None:
    r_drv = _run_pwos([
        "isolated-seat", "--config-json", str(CFG_SEAT),
        "--set", "single_machine_wsl.arena_root_posix=/mnt/c/work/seats",
        "plan-launch", "--adapter", "cc", "--model", "m1",
    ], cwd=tmp_path)
    assert r_drv.returncode == 2
    assert "DRVFS_ACTIVE_KIT_FORBIDDEN" in r_drv.stderr

    cfg = isolated_seat.load_config(CFG_SEAT)
    ev = tmp_path / "ev.txt"
    ev.write_text("data=1\n", encoding="utf-8")
    kit = tmp_path / "b11_kit"
    isolated_seat.build_sealed_kit(kit_dir=kit, charge_text="# Charge\r\nLine 2\r\n", input_files=[ev], cfg=cfg)
    assert b"\r" not in (kit / "charge.md").read_bytes()

    plan = isolated_seat.render_seat_launch_plan(cfg=cfg, wave_id="w11", seat_id="s11", adapter_id="cc", model_id="m1")
    assert plan["runner_script_lf_only"] is True
    assert "task_result.md.tmp" in plan["runner_script"]


def test_b12_fault_injection_tampered_digest_and_cas_race_rollback(tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    work_a = tmp_path / "work_a"
    work_b = tmp_path / "work_b"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(bare)], stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    subprocess.run(["git", "clone", "-q", str(bare), str(work_a)], stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    for cmd in (["git", "config", "user.name", "A"], ["git", "config", "user.email", "a@e.local"]):
        subprocess.run(cmd, cwd=str(work_a), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    (work_a / "base.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "base.txt"], cwd=str(work_a), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    subprocess.run(["git", "commit", "-q", "-m", "v1"], cwd=str(work_a), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=str(work_a), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    old_oid = subprocess.check_output(["git", "-C", str(work_a), "rev-parse", "HEAD"], text=True, shell=False, creationflags=NO_WIN).strip()

    # Concurrent peer advances main
    subprocess.run(["git", "clone", "-q", str(bare), str(work_b)], stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    for cmd in (["git", "config", "user.name", "B"], ["git", "config", "user.email", "b@e.local"]):
        subprocess.run(cmd, cwd=str(work_b), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    (work_b / "peer.txt").write_text("peer\n", encoding="utf-8")
    subprocess.run(["git", "add", "peer.txt"], cwd=str(work_b), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    subprocess.run(["git", "commit", "-q", "-m", "peer"], cwd=str(work_b), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=str(work_b), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    peer_oid = subprocess.check_output(["git", "-C", str(work_b), "rev-parse", "HEAD"], text=True, shell=False, creationflags=NO_WIN).strip()

    # Stale CAS push is rejected cleanly leaving peer_oid untouched
    (work_a / "pw.txt").write_text("adopt\n", encoding="utf-8")
    subprocess.run(["git", "add", "pw.txt"], cwd=str(work_a), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    subprocess.run(["git", "commit", "-q", "-m", "adopt"], cwd=str(work_a), stdin=subprocess.DEVNULL, check=True, shell=False, creationflags=NO_WIN)
    r_cas = subprocess.run(
        ["git", "-C", str(work_a), "push", f"--force-with-lease=refs/heads/main:{old_oid}", "origin", "HEAD:refs/heads/main"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, shell=False, creationflags=NO_WIN,
    )
    assert r_cas.returncode != 0
    remote_head = subprocess.check_output(["git", "--git-dir", str(bare), "rev-parse", "refs/heads/main"], text=True, shell=False, creationflags=NO_WIN).strip()
    assert remote_head == peer_oid

    # Tampered learn proposal digest is rejected
    cfg = learn_engine.load_config(CFG_LEARN)
    cfg["proposal_id"] = "b12-valid"
    cfg["candidates"] = [{"id": "c1", "kind": "pattern_doc", "target_path": "docs/architecture/x.md", "summary": "ok", "content": "# Ok\n", "evidence_ids": ["e1"]}]
    prop = learn_engine.evaluate_proposal(cfg)
    tampered = dict(prop, proposal_id="b12-tampered")
    with pytest.raises(learn_engine.LearnEngineRefusal) as exc:
        learn_engine.verify_approval(tampered, {"approved": True, "proposal_sha256": prop["proposal_sha256"], "approved_by": "op"})
    assert exc.value.code == "PROPOSAL_DIGEST_TAMPERED"
