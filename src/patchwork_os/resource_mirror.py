# SPDX-License-Identifier: Apache-2.0
"""Packaged resource mirror: one check that every documented tree is byte-identical under resources/.

The wheel ships copies of the procedure catalog and architecture documents under
``src/patchwork_os/resources/``.  Instead of a hand-maintained list of mirrored files,
the mirrored *roots* are declared once in ``config/resource_mirror.example.json`` and every
file below them is compared.  The layout resolves through the same canonical resolver as every
other skeleton CLI (``patchwork_os.config_loader.resolve_locked_config``: ``config-json <
input-json < --set``), so an unknown top-level key fails closed with ``UNKNOWN_SCHEMA_KEY``.

Drift codes: ``MIRROR_MISSING`` (source file has no packaged copy), ``MIRROR_DRIFT``
(bytes differ), ``MIRROR_ORPHAN`` (packaged copy without a source file).

Scope codes: ``MIRROR_SOURCE_MISSING`` (a ``required`` root or file does not exist),
``MIRROR_SOURCE_EMPTY`` (a ``required`` root holds no file) and ``MIRROR_SCOPE_EMPTY`` (nothing
was compared at all while something is required).  A wrong ``repo_root`` therefore can never
report ``in_sync: true`` over zero files, while an entry listed in ``optional`` may be absent
(reported under ``scope.optional_missing``) without failing the check.

``sync`` is dry-run unless ``--set execute=true`` and refuses (``MIRROR_SCOPE_INCOMPLETE``) while
any scope finding is open, because a missing source would otherwise turn every packaged copy
into an orphan to delete.  Exit codes: 0 in sync, 1 drift or scope finding, 2 refused.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config

CONFIG_KIND = "pwos-resource-mirror-config"
SCOPE_CODES = frozenset({"MIRROR_SOURCE_MISSING", "MIRROR_SOURCE_EMPTY", "MIRROR_SCOPE_EMPTY"})


def _walk(base: Path, ignore: Sequence[str]) -> List[Path]:
    if not base.exists():
        return []
    if base.is_file():
        return [base]
    return sorted(p for p in base.rglob("*")
                  if p.is_file() and not any(part in ignore for part in p.relative_to(base).parts))


def _entries(layout: Mapping[str, Any]) -> List[str]:
    return list(layout.get("roots", [])) + list(layout.get("files", []))


def validate_layout(layout: Mapping[str, Any]) -> Dict[str, Any]:
    """Shape checks shared by ``check`` and ``sync``; refusals carry a stable code."""
    for key in ("roots", "files", "required", "optional", "ignore_names"):
        value = layout.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            raise ConfigRefusal("LAYOUT_INVALID", f"{key} must be a list of non-empty strings")
    entries = _entries(layout)
    if not entries:
        raise ConfigRefusal("LAYOUT_INVALID", "roots and files are both empty")
    unknown = sorted((set(layout.get("required", [])) | set(layout.get("optional", []))) - set(entries))
    if unknown:
        raise ConfigRefusal("LAYOUT_INVALID", "required/optional name undeclared entries: " + ",".join(unknown))
    both = sorted(set(layout.get("required", [])) & set(layout.get("optional", [])))
    if both:
        raise ConfigRefusal("LAYOUT_INVALID", "entries both required and optional: " + ",".join(both))
    undeclared = sorted(set(entries) - set(layout.get("required", [])) - set(layout.get("optional", [])))
    if undeclared:
        raise ConfigRefusal("LAYOUT_INVALID", "every root/file must be required or optional: " + ",".join(undeclared))
    root = Path(str(layout.get("repo_root", "."))).resolve()
    if not root.is_dir():
        raise ConfigRefusal("REPO_ROOT_MISSING", root.name or str(root))
    resources_dir = layout.get("resources_dir")
    if not isinstance(resources_dir, str) or not resources_dir.strip():
        raise ConfigRefusal("LAYOUT_INVALID", "resources_dir must be a non-empty string")
    for rel in [resources_dir, *entries]:
        target = (root / rel).resolve()
        if target == root or root not in target.parents:
            raise ConfigRefusal("MIRROR_PATH_ESCAPES_ROOT", rel)
    return {"repo_root": root, "resources": root / resources_dir}


def mirror_plan(layout: Mapping[str, Any]) -> Dict[str, Any]:
    paths = validate_layout(layout)
    root, res = paths["repo_root"], paths["resources"]
    ignore = list(layout.get("ignore_names", []))
    required = set(layout.get("required", []))
    findings: List[Dict[str, str]] = []
    scope: Dict[str, List[str]] = {"required_missing": [], "required_empty": [], "optional_missing": []}
    sources: set[str] = set()
    for entry in _entries(layout):
        base = root / entry
        if not base.exists():
            if entry in required:
                scope["required_missing"].append(entry)
                findings.append({"code": "MIRROR_SOURCE_MISSING", "path": entry})
            else:
                scope["optional_missing"].append(entry)
            continue
        walked = _walk(base, ignore)
        if not walked and entry in required:
            scope["required_empty"].append(entry)
            findings.append({"code": "MIRROR_SOURCE_EMPTY", "path": entry})
        for src in walked:
            rel = src.relative_to(root).as_posix()
            sources.add(rel)
            dst = res / rel
            if not dst.is_file():
                findings.append({"code": "MIRROR_MISSING", "path": rel})
            elif dst.read_bytes() != src.read_bytes():
                findings.append({"code": "MIRROR_DRIFT", "path": rel})
    if not sources and required:
        findings.append({"code": "MIRROR_SCOPE_EMPTY", "path": "."})
    for entry in _entries(layout):
        for dst in _walk(res / entry, ignore):
            rel = dst.relative_to(res).as_posix()
            if rel not in sources:
                findings.append({"code": "MIRROR_ORPHAN", "path": rel})
    return {"in_sync": not findings, "mirrored_files": len(sources), "findings": findings,
            "scope": {**scope, "entries": len(_entries(layout)), "required": len(required)}}


def mirror_sync(layout: Mapping[str, Any], *, execute: bool) -> Dict[str, Any]:
    plan = mirror_plan(layout)
    blocking = [f for f in plan["findings"] if f["code"] in SCOPE_CODES]
    if blocking:
        raise ConfigRefusal("MIRROR_SCOPE_INCOMPLETE", ",".join(sorted({f["path"] for f in blocking})))
    paths = validate_layout(layout)
    root, res = paths["repo_root"], paths["resources"]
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


def load_config(config_json: Any, input_json: Any = None, set_pairs: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Resolve the mirror layout through the canonical locked-key resolver and validate its shape."""
    cfg = resolve_locked_config(config_json, input_json, set_pairs, expected_kind=CONFIG_KIND)
    if not isinstance(cfg.get("execute", False), bool):
        raise ConfigRefusal("LAYOUT_INVALID", "execute must be a boolean")
    return cfg


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos resource-mirror", description=__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    parser.add_argument("command", choices=("check", "sync"))
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json")
        layout = load_config(args.config_json, args.input_json, args.manual_set)
        if args.command == "check":
            result = mirror_plan(layout)
            code = 0 if result["in_sync"] else 1
        else:
            result = mirror_sync(layout, execute=layout.get("execute") is True)
            code = 0
        result["config_sha256"] = layout["_config_provenance"]["effective_sha256"]
    except ConfigRefusal as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
