# SPDX-License-Identifier: Apache-2.0
"""Packaged resource mirror: canonical resolver (F08), required scope (F09) and repository parity."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from patchwork_os import resource_mirror as rm
from patchwork_os.config_loader import ConfigRefusal

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / "config" / "resource_mirror.example.json"


def _layout(root: Path, **overrides) -> dict:
    doc = json.loads(CONFIG.read_text(encoding="utf-8"))
    doc.update({"repo_root": root.as_posix(), **overrides})
    return rm.load_config(doc)


def _tree(root: Path) -> None:
    for rel in ("skills/a/SKILL.md", "docs/architecture/x.md", "knowledge/k.md", "templates/t.md",
                "docs/terminal-messaging.md", "config/domain_cmd.example.json", "config/pwos_cmd.example.json"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{rel}\n", encoding="utf-8")


def test_repository_mirror_is_in_sync(capsys) -> None:
    code = rm.main(["--config-json", str(CONFIG), "--set", f"repo_root={REPO_ROOT.as_posix()}", "check"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out["findings"]
    assert out["in_sync"] is True and out["mirrored_files"] > 0 and out["scope"]["required_missing"] == []
    assert (REPO_ROOT / "src/patchwork_os/resources/templates/host-rules.example.md").read_bytes() == \
        (REPO_ROOT / "templates/host-rules.example.md").read_bytes()


@pytest.mark.parametrize("argv,code", [
    (["--set", "mirrored_filez=1", "check"], "UNKNOWN_SCHEMA_KEY"),
    (["--set", "kind=other", "check"], "LOCKED_KEY_OVERRIDE_REFUSED"),
    (["check"], None),
])
def test_cli_uses_the_canonical_resolver(argv, code, capsys) -> None:
    rc = rm.main(["--config-json", str(CONFIG), "--set", f"repo_root={REPO_ROOT.as_posix()}", *argv])
    captured = capsys.readouterr()
    if code is None:
        assert rc == 0
    else:
        assert rc == 2 and json.loads(captured.err)["code"] == code
    assert rm.main(["check"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "CONFIG_REQUIRED"


def test_wrong_root_is_never_reported_in_sync(tmp_path: Path, capsys) -> None:
    empty = rm.mirror_plan(_layout(tmp_path))
    assert empty["in_sync"] is False and empty["mirrored_files"] == 0
    codes = sorted({f["code"] for f in empty["findings"]})
    assert codes == ["MIRROR_SCOPE_EMPTY", "MIRROR_SOURCE_MISSING"]
    assert sorted(empty["scope"]["required_missing"]) == sorted(json.loads(CONFIG.read_text())["required"])
    with pytest.raises(ConfigRefusal) as exc:
        rm.mirror_sync(_layout(tmp_path, execute=True), execute=True)
    assert exc.value.code == "MIRROR_SCOPE_INCOMPLETE"
    assert rm.main(["--config-json", str(CONFIG), "--set", f"repo_root={tmp_path.as_posix()}", "check"]) == 1
    capsys.readouterr()
    with pytest.raises(ConfigRefusal) as exc:
        rm.mirror_plan(_layout(tmp_path / "absent"))
    assert exc.value.code == "REPO_ROOT_MISSING"


def test_required_empty_root_optional_missing_and_sync_roundtrip(tmp_path: Path) -> None:
    _tree(tmp_path)
    (tmp_path / "knowledge" / "k.md").unlink()
    hollow = rm.mirror_plan(_layout(tmp_path))
    assert {"code": "MIRROR_SOURCE_EMPTY", "path": "knowledge"} in hollow["findings"]
    optional = _layout(tmp_path, required=["skills", "docs", "templates", "config/domain_cmd.example.json", "config/pwos_cmd.example.json"],
                       optional=["knowledge"])
    plan = rm.mirror_plan(optional)
    assert not [f for f in plan["findings"] if f["code"] in rm.SCOPE_CODES]
    assert {f["code"] for f in plan["findings"]} == {"MIRROR_MISSING"} and plan["mirrored_files"] == 6
    synced = rm.mirror_sync(optional, execute=True)
    assert synced["after"]["in_sync"] is True
    (tmp_path / "src/patchwork_os/resources/templates/orphan.md").write_text("x\n", encoding="utf-8")
    (tmp_path / "templates/t.md").write_text("changed\n", encoding="utf-8")
    drift = {(f["code"], f["path"]) for f in rm.mirror_plan(optional)["findings"]}
    assert drift == {("MIRROR_ORPHAN", "templates/orphan.md"), ("MIRROR_DRIFT", "templates/t.md")}
    assert rm.mirror_sync(optional, execute=True)["after"]["in_sync"] is True


@pytest.mark.parametrize("overrides,code", [
    ({"roots": ["../outside"], "required": ["../outside"], "files": []}, "MIRROR_PATH_ESCAPES_ROOT"),
    ({"resources_dir": ".."}, "MIRROR_PATH_ESCAPES_ROOT"),
    ({"required": ["skills"]}, "LAYOUT_INVALID"),
    ({"optional": ["skills"]}, "LAYOUT_INVALID"),
    ({"roots": "skills"}, "LAYOUT_INVALID"),
])
def test_layout_refusals(tmp_path: Path, overrides, code) -> None:
    _tree(tmp_path)
    with pytest.raises(ConfigRefusal) as exc:
        rm.mirror_plan(_layout(tmp_path, **overrides))
    assert exc.value.code == code
