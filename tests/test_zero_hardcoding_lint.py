# SPDX-License-Identifier: Apache-2.0
"""Zero-hardcoding lint and runtime-prefixed hook sprawl lint."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from patchwork_os import zero_hardcoding_lint as z
from patchwork_os.config_loader import ConfigRefusal

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / "config" / "zero_hardcoding_lint.example.json"


def _codes(text: str, **kw) -> list[str]:
    return [f["code"] for f in z.lint_python_source("x.py", text, **kw)]


def test_each_rule_fires_once_and_docstrings_are_ignored() -> None:
    assert _codes('P = "/home/someone/project/file.txt"\n') == ["HC001_ABSOLUTE_PATH"]
    assert _codes('P = "C:\\\\Work\\\\repo\\\\x"\n') == ["HC001_ABSOLUTE_PATH"]
    assert _codes('ROUTE = "/api/health"\n') == []
    assert _codes('U = "https://api.example.com/v1"\n') == ["HC002_NETWORK_ENDPOINT"]
    assert _codes('U = "http://127.0.0.1:8080/x"\n') == []
    assert _codes('U = "http://192.0.2.10/doc-range"\n') == []
    assert _codes('IP = "10.1.2.3"\n') == ["HC002_NETWORK_ENDPOINT"]
    assert _codes('M = "someone@example.org"\n') == ["HC003_EMAIL_LITERAL"]
    assert _codes('api_token = "abc123"\n') == ["HC004_CREDENTIAL_LITERAL"]
    assert _codes('token_budget_tier = "small"\n') == []
    assert _codes('def f():\n    """See /home/someone/x and https://example.com."""\n') == []


def test_cli_layer_rule_and_shared_scaffold() -> None:
    bare = "import argparse\np = argparse.ArgumentParser()\np.add_argument('--config-json')\n"
    findings = z.lint_python_source("tool.py", bare, check_cli_layers=True)
    assert [f["code"] for f in findings] == ["HC005_CLI_LAYERS_MISSING", "HC006_CLI_RESOLVER_BYPASS"]
    assert "--input-json" in findings[0]["excerpt"] and "--set" in findings[0]["excerpt"]
    shared = ("import argparse\nfrom .config_loader import add_three_layer_cli_arguments, resolve_locked_config\n"
              "p = argparse.ArgumentParser()\nadd_three_layer_cli_arguments(p)\n"
              "cfg = resolve_locked_config(a.config_json, a.input_json, a.manual_set, expected_kind='k')\n")
    assert z.lint_python_source("tool.py", shared, check_cli_layers=True) == []


def test_pragma_requires_reason_and_allow_requires_reason(tmp_path: Path) -> None:
    assert _codes('U = "https://api.example.com"  # pwos: allow-hardcode HC002 documented upstream\n') == []
    assert _codes('U = "https://api.example.com"  # pwos: allow-hardcode HC002\n') == ["HC000_PRAGMA_REASON_REQUIRED"]
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text('U = "https://api.example.com"\n', encoding="utf-8")
    with pytest.raises(ConfigRefusal) as exc:
        z.lint_hardcoding(tmp_path, {"source_roots": ["src"], "allow": [{"path_glob": "*", "code": "HC002"}]})
    assert exc.value.code == "ALLOW_REASON_REQUIRED"
    ok = z.lint_hardcoding(tmp_path, {"source_roots": ["src"],
                                      "allow": [{"path_glob": "src/m.py", "code": "HC002", "reason": "fixture"}]})
    assert ok["finding_count"] == 0 and ok["suppressed_count"] == 1


def test_hook_sprawl_detects_runtime_prefixed_copies(tmp_path: Path) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for prefix in ("codex", "kiro"):
        (hooks / f"{prefix}_stop_gate.py").write_text(f"# {prefix}\nprint('stop gate')\n", encoding="utf-8")
    (hooks / "neutral_gate.py").write_text("print('neutral')\n", encoding="utf-8")
    report = z.lint_hook_sprawl(tmp_path, {"hook_roots": ["hooks"], "runtime_prefixes": ["codex", "kiro"]})
    codes = sorted(f["code"] for f in report["findings"])
    assert codes == ["HS001_RUNTIME_PREFIXED_DUPLICATE", "HS002_IDENTICAL_BODY"]
    with pytest.raises(ConfigRefusal):
        z.lint_hook_sprawl(tmp_path, {"hook_roots": ["hooks"], "runtime_prefixes": []})


def test_repository_source_is_clean_under_example_config(capsys) -> None:
    code = z.main(["--config-json", str(CONFIG), "--set", f"repo_root={REPO_ROOT.as_posix()}", "all"])
    out = json.loads(capsys.readouterr().out)
    assert out["finding_count"] == 0, out["reports"]
    assert code == 0
    assert z.main(["--config-json", str(CONFIG), "--set", "kind=other", "all"]) == 2


# ---------------------------------------------------------------------------
# R2 regressions: one resolver for every delegated CLI (F08 root) and scope completeness (F09).
# ---------------------------------------------------------------------------

def test_legacy_resolver_in_a_cli_is_reported() -> None:
    legacy = ("import argparse\nfrom .config_loader import add_three_layer_cli_arguments, load_layered_config\n"
              "p = argparse.ArgumentParser()\nadd_three_layer_cli_arguments(p)\n"
              "cfg = load_layered_config(defaults={}, config_json=None)\n")
    findings = z.lint_python_source("tool.py", legacy, check_cli_layers=True)
    assert [(f["code"], f["excerpt"]) for f in findings] == [("HC006_CLI_RESOLVER_BYPASS", "load_layered_config")]
    assert z.lint_python_source("lib.py", legacy, check_cli_layers=False) == []


def test_cli_scope_covers_every_delegated_command() -> None:
    from patchwork_os.cli import DELEGATED_COMMANDS
    scope = set(json.loads(CONFIG.read_text(encoding="utf-8"))["hardcode"]["cli_scope"])
    assert scope == {f"src/patchwork_os/{module}.py" for module in DELEGATED_COMMANDS.values()}


def test_missing_or_empty_required_roots_are_findings_not_a_clean_pass(tmp_path: Path, capsys) -> None:
    hard = {"source_roots": ["src"]}
    missing = z.lint_hardcoding(tmp_path, hard)
    assert missing["files_scanned"] == 0
    assert [f["code"] for f in missing["findings"]] == ["SC001_REQUIRED_ROOT_MISSING", "SC003_SCOPE_EMPTY"]
    (tmp_path / "src").mkdir()
    empty = z.lint_hardcoding(tmp_path, hard)
    assert [f["code"] for f in empty["findings"]] == ["SC002_REQUIRED_ROOT_EMPTY", "SC003_SCOPE_EMPTY"]
    (tmp_path / "src" / "m.py").write_text("X = 1\n", encoding="utf-8")
    clean = z.lint_hardcoding(tmp_path, hard)
    assert clean["finding_count"] == 0 and clean["files_scanned"] == 1
    assert clean["scope"]["entries"] == [{"root": "src", "kind": "required", "present": True, "files": 1}]

    sprawl = {"hook_roots": ["helpers", "hooks"], "optional_roots": ["hooks"], "runtime_prefixes": ["codex"]}
    no_helpers = z.lint_hook_sprawl(tmp_path, sprawl)
    assert [f["code"] for f in no_helpers["findings"]] == ["SC001_REQUIRED_ROOT_MISSING", "SC003_SCOPE_EMPTY"]
    optional_only = z.lint_hook_sprawl(tmp_path, {**sprawl, "optional_roots": ["helpers", "hooks"]})
    assert optional_only["finding_count"] == 0 and optional_only["scope"]["empty_optional_scope"] is True
    (tmp_path / "helpers").mkdir()
    (tmp_path / "helpers" / "status.js").write_text("console.log(1)\n", encoding="utf-8")
    present = z.lint_hook_sprawl(tmp_path, sprawl)
    assert present["finding_count"] == 0 and present["files_scanned"] == 1
    for bad, code in (({"source_roots": ["../outside"]}, "SCOPE_ROOT_ESCAPES_REPO"),
                      ({"source_roots": ["src"], "optional_roots": ["other"]}, "OPTIONAL_ROOT_NOT_IN_SCOPE"),
                      ({"source_roots": "src"}, "SCOPE_INVALID")):
        with pytest.raises(ConfigRefusal) as exc:
            z.lint_hardcoding(tmp_path, bad)
        assert exc.value.code == code
    with pytest.raises(ConfigRefusal) as exc:
        z.lint_hardcoding(tmp_path / "absent", hard)
    assert exc.value.code == "REPO_ROOT_MISSING"

    empty_root = tmp_path / "empty-checkout"
    empty_root.mkdir()
    assert z.main(["--config-json", str(CONFIG), "--set", f"repo_root={empty_root.as_posix()}", "all"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and all(r["files_scanned"] == 0 for r in out["reports"])
