# SPDX-License-Identifier: Apache-2.0
"""Packaged resource mirror: one check that every documented tree is byte-identical under resources/.

The wheel ships copies of the procedure catalog and architecture documents under
``src/patchwork_os/resources/``.  Instead of a hand-maintained list of mirrored files,
the mirrored *roots* are declared once (``DEFAULT_LAYOUT``, overridable through
``config-json < input-json < --set``) and every file below them is compared.

Drift codes: ``MIRROR_MISSING`` (source file has no packaged copy), ``MIRROR_DRIFT``
(bytes differ), ``MIRROR_ORPHAN`` (packaged copy without a source file).
``sync`` is dry-run unless ``--set execute=true``.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .config_loader import add_three_layer_cli_arguments, load_layered_config

DEFAULT_LAYOUT: Dict[str, Any] = {
    "repo_root": ".",
    "resources_dir": "src/patchwork_os/resources",
    "roots": ["skills", "docs/architecture", "knowledge", "templates"],
    "files": ["docs/terminal-messaging.md"],
    "ignore_names": ["__pycache__", ".DS_Store"],
    "execute": False,
}


def _walk(base: Path, ignore: Sequence[str]) -> List[Path]:
    if not base.exists():
        return []
    if base.is_file():
        return [base]
    return sorted(p for p in base.rglob("*") if p.is_file() and not any(part in ignore for part in p.parts))


def mirror_plan(layout: Mapping[str, Any]) -> Dict[str, Any]:
    root = Path(layout["repo_root"]).resolve()
    res = root / layout["resources_dir"]
    ignore = list(layout.get("ignore_names", []))
    findings: List[Dict[str, str]] = []
    sources: set[str] = set()
    for entry in list(layout["roots"]) + list(layout.get("files", [])):
        for src in _walk(root / entry, ignore):
            rel = src.relative_to(root).as_posix()
            sources.add(rel)
            dst = res / rel
            if not dst.is_file():
                findings.append({"code": "MIRROR_MISSING", "path": rel})
            elif dst.read_bytes() != src.read_bytes():
                findings.append({"code": "MIRROR_DRIFT", "path": rel})
    for entry in list(layout["roots"]) + list(layout.get("files", [])):
        for dst in _walk(res / entry, ignore):
            rel = dst.relative_to(res).as_posix()
            if rel not in sources:
                findings.append({"code": "MIRROR_ORPHAN", "path": rel})
    return {"in_sync": not findings, "mirrored_files": len(sources), "findings": findings}


def mirror_sync(layout: Mapping[str, Any], *, execute: bool) -> Dict[str, Any]:
    plan = mirror_plan(layout)
    root = Path(layout["repo_root"]).resolve()
    res = root / layout["resources_dir"]
    applied = []
    for f in plan["findings"]:
        action = "delete" if f["code"] == "MIRROR_ORPHAN" else "copy"
        if execute:
            target = res / f["path"]
            if action == "copy":
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / f["path"], target)
            else:
                target.unlink()
        applied.append({**f, "action": action, "executed": execute})
    return {"dry_run": not execute, "actions": applied, "after": mirror_plan(layout) if execute else None}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos resource-mirror", description=__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    parser.add_argument("command", choices=("check", "sync"))
    args = parser.parse_args(argv)
    layout = load_layered_config(defaults=DEFAULT_LAYOUT, config_json=args.config_json,
                                 input_json=args.input_json, manual_set_pairs=args.manual_set)
    if args.command == "check":
        result = mirror_plan(layout)
        code = 0 if result["in_sync"] else 1
    else:
        result = mirror_sync(layout, execute=layout.get("execute") is True)
        code = 0
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
