# SPDX-License-Identifier: Apache-2.0
"""Packaged resource mirror: one check that every documented tree is byte-identical under resources/.

The wheel ships copies of the procedure catalog and architecture documents under
``src/patchwork_os/resources/``.  Instead of a hand-maintained list of mirrored files,
the mirrored *roots* are declared once in ``config/resource_mirror.example.json`` and every
file below them is compared.  The layout resolves through the same canonical resolver as every
other skeleton CLI (``patchwork_os.config_loader.resolve_locked_config``: ``config-json <
input-json < --set``), so an unknown top-level key fails closed with ``UNKNOWN_SCHEMA_KEY``.

Optional ``runtime_skill_mirrors`` map each family to a list of skill roots.
Only canonical skill files are copied there. Other runtime files are never pruned.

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
import stat
import sys
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config
from .fs_safety import atomic_write_bytes

CONFIG_KIND = "pwos-resource-mirror-config"
SCOPE_CODES = frozenset({"MIRROR_SOURCE_MISSING", "MIRROR_SOURCE_EMPTY", "MIRROR_SCOPE_EMPTY"})


def _linked(path: Path) -> bool:
    """Include junctions even on Python versions without Path.is_junction."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    attrs = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _alias_or_guard(base: Path, dst: Path, src: Optional[Path] = None) -> bool:
    """A true alias already matches. Never copy or prune through other links."""
    if src is not None and dst.exists() and dst.samefile(src):
        return True
    if not dst.is_relative_to(base) or ".." in dst.parts:
        raise ConfigRefusal("MIRROR_PATH_ESCAPES_ROOT", dst.name)
    cur = base
    for part in dst.relative_to(base).parts:
        cur = cur / part
        if _linked(cur):
            raise ConfigRefusal("MIRROR_LINK_REFUSED", cur.name)
        if cur.exists() and not (cur.is_file() if cur == dst else cur.is_dir()):
            raise ConfigRefusal("MIRROR_TARGET_INVALID", cur.name)
    if dst.is_file() and dst.stat().st_nlink > 1:
        raise ConfigRefusal("MIRROR_LINK_REFUSED", dst.name)
    return False


def _walk(base: Path, ignore: Sequence[str], source: Optional[Path] = None) -> List[Path]:
    # Do not recurse through directory junctions during orphan discovery.
    if _linked(base):
        if source is not None and source.exists() and base.exists() and base.samefile(source):
            return []
        raise ConfigRefusal("MIRROR_LINK_REFUSED", base.name)
    if not base.exists():
        return []
    if base.is_file():
        return [base]
    return [p for child in sorted(base.iterdir()) if child.name not in ignore
            for p in _walk(child, ignore, source / child.name if source is not None else None)]


def _runtime_targets(layout: Mapping[str, Any], root: Path) -> Dict[str, tuple[Path, Path]]:
    families = layout.get("runtime_skill_mirrors", {})
    if not isinstance(families, Mapping):
        raise ConfigRefusal("LAYOUT_INVALID", "runtime_skill_mirrors")
    skill_root = layout.get("skills_root")
    if families and (skill_root not in layout.get("roots", []) or skill_root not in layout.get("required", [])):
        raise ConfigRefusal("LAYOUT_INVALID", "skills_root must be a required root")
    targets = {}
    for family, locations in families.items():
        if not isinstance(family, str) or not family.strip() or not isinstance(locations, list) or not locations:
            raise ConfigRefusal("LAYOUT_INVALID", "expected a non-empty list per family")
        for index, location in enumerate(locations):
            if not isinstance(location, str) or not location.strip():
                raise ConfigRefusal("LAYOUT_INVALID", "expected a skill root")
            raw = location.replace("\\", "/")
            base = Path.home().resolve() if raw.startswith("~/") else root
            rel = raw.removeprefix("~/").removeprefix("{repo_root}/")
            if not Path(rel).parts or PureWindowsPath(rel).anchor or ".." in Path(rel).parts:
                raise ConfigRefusal("MIRROR_PATH_ESCAPES_ROOT", location)
            dst = base / rel
            if dst in {root / skill_root, root / layout["resources_dir"] / skill_root}:
                continue
            if any(
                dst.is_relative_to(root / item) or (root / item).is_relative_to(dst)
                for item in [layout["resources_dir"], *_entries(layout)]
            ):
                raise ConfigRefusal("MIRROR_OVERLAP", location)
            targets[f"{family}[{index}]"] = (base, dst)
    # A secondary link to another declared, direct target needs no second write.
    direct = [dst for _, dst in targets.values() if dst.is_dir() and not _linked(dst)]
    for key, (_, dst) in list(targets.items()):
        if dst.is_dir() and _linked(dst) and any(dst.samefile(other) for other in direct):
            del targets[key]
    return targets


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
    return {"repo_root": root, "resources": root / resources_dir, "runtime": _runtime_targets(layout, root)}


def _dest(paths: Mapping[str, Any], layout: Mapping[str, Any], rel: str,
          runtime: Optional[str]) -> tuple[Path, Path]:
    if runtime is None:
        return paths["repo_root"], paths["resources"] / rel
    base, dst = paths["runtime"][runtime]
    return base, dst / Path(rel).relative_to(layout["skills_root"])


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
            runtime_targets = paths["runtime"] if entry == layout.get("skills_root") else {}
            for runtime in [None, *runtime_targets]:
                boundary, dst = _dest(paths, layout, rel, runtime)
                if _alias_or_guard(boundary, dst, src):
                    continue
                if dst.is_file() and dst.read_bytes() == src.read_bytes():
                    continue
                code = "MIRROR_DRIFT" if dst.is_file() else "MIRROR_MISSING"
                findings.append({"code": code, "path": rel, **({"runtime": runtime} if runtime else {})})
    if not sources and required:
        findings.append({"code": "MIRROR_SCOPE_EMPTY", "path": "."})
    for entry in _entries(layout):
        for dst in _walk(res / entry, ignore, root / entry):
            rel = dst.relative_to(res).as_posix()
            if rel not in sources:
                _alias_or_guard(root, dst)
                findings.append({"code": "MIRROR_ORPHAN", "path": rel})
    return {"in_sync": not findings, "mirrored_files": len(sources), "findings": findings,
            "scope": {**scope, "entries": len(_entries(layout)), "required": len(required)}}


def mirror_sync(layout: Mapping[str, Any], *, execute: bool) -> Dict[str, Any]:
    plan = mirror_plan(layout)
    blocking = [f for f in plan["findings"] if f["code"] in SCOPE_CODES]
    if blocking:
        raise ConfigRefusal("MIRROR_SCOPE_INCOMPLETE", ",".join(sorted({f["path"] for f in blocking})))
    paths = validate_layout(layout)
    root = paths["repo_root"]
    applied = []
    for f in plan["findings"]:
        action = "delete" if f["code"] == "MIRROR_ORPHAN" else "copy"
        if execute:
            boundary, target = _dest(paths, layout, f["path"], f.get("runtime"))
            source = root / f["path"] if action == "copy" else None
            if _alias_or_guard(boundary, target, source):
                continue
            if source is not None:
                atomic_write_bytes(target, source.read_bytes())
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
