# SPDX-License-Identifier: Apache-2.0
"""Docs and registry stay in step: README subsystem table, the one-resolver contract and skill commands (F14)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from patchwork_os import cli

REPO_ROOT = Path(__file__).resolve().parents[1]
README = REPO_ROOT / "README.md"
NUMBER_WORDS = {8: "Eight", 9: "Nine", 10: "Ten", 11: "Eleven", 12: "Twelve", 13: "Thirteen", 14: "Fourteen", 15: "Fifteen"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _subsystem_rows() -> list[dict]:
    text = README.read_text(encoding="utf-8")
    header = "| Command | Module | Config | Test module | What it does |"
    assert header in text
    block = text.split(header, 1)[1].split("\n\n", 1)[0].strip().splitlines()[1:]
    rows = []
    for line in block:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        ticks = [re.findall(r"`([^`]+)`", c) for c in cells[:4]]
        rows.append({"command": ticks[0][0], "module": ticks[1][0], "config": ticks[2][0], "test": ticks[3][0]})
    return rows


def test_readme_table_is_the_delegated_command_registry() -> None:
    rows = _subsystem_rows()
    assert [r["command"] for r in rows] == [f"pwos {name}" for name in cli.DELEGATED_COMMANDS]
    assert [r["module"] for r in rows] == [f"{module}.py" for module in cli.DELEGATED_COMMANDS.values()]
    for row in rows:
        assert (REPO_ROOT / "src/patchwork_os" / row["module"]).is_file(), row
        assert (REPO_ROOT / row["config"]).is_file(), row
        assert (REPO_ROOT / row["test"]).is_file(), row
        assert json.loads((REPO_ROOT / row["config"]).read_text(encoding="utf-8"))["kind"].startswith("pwos-")
    count = len(cli.DELEGATED_COMMANDS)
    assert f"{NUMBER_WORDS[count]} pure-stdlib subsystems" in README.read_text(encoding="utf-8")


def _contract_cases(tmp_path: Path) -> list[tuple[str, list[str], list[str]]]:
    rows = {r["command"].split(" ", 1)[1]: r["config"] for r in _subsystem_rows()}
    graph = json.dumps({"repo_root": REPO_ROOT.as_posix(), "db_path": (tmp_path / "g.sqlite3").as_posix(),
                        "include": ["README.md"]})
    sets = {
        "cockpit-v2": ([], ["plan"]),
        "decision-cmd": ([], ["score"]),
        "tranche-binpack": (["total=12.01"], ["split"]),
        "calibrator": ([], ["validate"]),
        "machine-sync": ([], ["resolve-plan"]),
        "code-graph": ([f"graph={graph}"], ["build"]),
        "self-evolution": ([f"state_dir={json.dumps((tmp_path / 'evo').as_posix())}"], ["report"]),
        "zero-hardcoding-lint": ([f"repo_root={REPO_ROOT.as_posix()}"], ["hardcode"]),
        "resource-mirror": ([f"repo_root={REPO_ROOT.as_posix()}"], ["check"]),
        "cmd": ([], ["doctor"]),
        "isolated-seat": ([], ["contract"]),
        "learn": ([], ["contract"]),
        "pattern-extract": ([], ["contract"]),
        "template-gen": ([], ["list-groups"]),
        "artifact-studio": ([], ["contract"]),
    }
    assert set(sets) == set(cli.DELEGATED_COMMANDS)
    return [(name, ["--config-json", str(REPO_ROOT / rows[name])] + [a for s in sets[name][0] for a in ("--set", s)],
             sets[name][1]) for name in cli.DELEGATED_COMMANDS]


def _refusal_code(err: str) -> str:
    doc = json.loads(err.strip().splitlines()[-1])
    return doc.get("code") or doc.get("refusal_code")


def test_every_delegated_command_shares_the_positive_typo_and_locked_key_contract(tmp_path: Path, capsys) -> None:
    for name, base, command in _contract_cases(tmp_path):
        assert cli.main([name, *base, *command]) == 0, (name, capsys.readouterr().err)
        capsys.readouterr()
        assert cli.main([name, *base, "--set", "mirrored_filez=1", *command]) == 2, name
        assert _refusal_code(capsys.readouterr().err) == "UNKNOWN_SCHEMA_KEY", name
        assert cli.main([name, *base, "--set", "kind=pwos-other", *command]) == 2, name
        assert _refusal_code(capsys.readouterr().err) in ("LOCKED_KEY_OVERRIDE_REFUSED", "MAX_OVERRIDES_EXCEEDED"), name
        assert cli.main([name, *command]) == 2, name
        assert _refusal_code(capsys.readouterr().err) == "CONFIG_REQUIRED", name


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    return subprocess.run([sys.executable, "-B", *argv], cwd=str(REPO_ROOT), capture_output=True, env=env,
                          shell=False, creationflags=NO_WINDOW, timeout=120)


def test_cockpit_skill_launcher_commands_run_as_written() -> None:
    text = (REPO_ROOT / "skills/pwos-cockpit-cmd/SKILL.md").read_text(encoding="utf-8")
    commands = re.findall(r"`python -m (patchwork_os\.cockpit_entry [^`]+)`", text)
    assert commands, "the skill must show the launcher command"
    for command in commands:
        run = _run(["-m", *command.split()])
        assert run.returncode == 0, (command, run.stdout, run.stderr)
        assert json.loads(run.stdout)["mode"] == "dry_run"
    assert "EXECUTION_NOT_BOUND_IN_SKELETON" in text
    unbound = _run(["-m", "patchwork_os.cockpit_entry", "--config", "config/cockpit_entry.example.json", "--shutdown"])
    assert unbound.returncode == 2 and json.loads(unbound.stdout)["code"] == "EXECUTION_NOT_BOUND_IN_SKELETON"


@pytest.mark.parametrize("skill", ["pwos-machine-sync", "pwos-decision-cmd", "pwos-self-evolution", "pwos-cockpit-cmd", "pwos-cmd", "pwos-class-flow", "pwos-isolated-seat-deploy", "pwos-learn", "pwos-artifact-render"])
def test_edited_skills_are_mirrored_byte_for_byte(skill: str) -> None:
    rel = f"skills/{skill}/SKILL.md"
    assert (REPO_ROOT / rel).read_bytes() == (REPO_ROOT / "src/patchwork_os/resources" / rel).read_bytes()
