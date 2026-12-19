# SPDX-License-Identifier: Apache-2.0
"""OS/machine-agnostic 5-runtime parity and sync engine.

One neutral source of truth (a host-rule document, a hook registry, a statusline/HUD
contract, a skill/agent inventory and an MCP server catalog) is projected into each
runtime's own files.  This module measures drift between the source and every
projection, and can write projections back, without any host name, user name or
absolute path in code: every location is a config value resolved per ``os.name``.

Five comparison surfaces (each yields ``PROJECTION_ABSENT``, ``PROJECTION_DRIFT``,
``PROJECTION_UNMANAGED`` or nothing):

``host_rules``   marker-delimited managed block inside each runtime instruction file;
                 only the text between ``BEGIN``/``END`` markers is owned, everything
                 outside is preserved.  ``classify_existing`` returns ``no_markers``,
                 ``single_block`` or ``malformed``.
``statusline``   required settings subset per runtime (recursive dotted-path diff).
``hooks``        each runtime's rendered hook projection equals the canonical render
                 of the neutral registry (``matcher`` first, remaining keys sorted).
``skills``       skill package digests (sorted ``[relpath, sha256]`` manifest, no links,
                 size/depth caps) equal across every runtime skill root.
``mcp``          normalized ``{server: {command, args, env_keys}}`` per runtime equals the
                 neutral catalog (secrets never compared: only env *key names*).

Modes: ``audit`` (read-only, exit 0), ``verify-parity`` (exit 0 only when every active
surface and every runtime was measured and in sync; 1 on drift or incomplete measurement),
``sync`` (dry-run unless ``--set execute=true``; writes temp file + ``os.replace``
after a ``.bak-<utc>`` backup).  Refusals exit 2.  A surface that could not be
measured is reported as ``{"status": "not_run", "blocked_by": <reason>}``, never ok, and it
makes the top-level ``parity_status`` ``not_measured`` (or ``drifted``) - never ``in_sync``.

One active-surface list (:func:`active_surfaces`) gates ``resolve-plan``, :func:`probe` and
:func:`plan_sync`: an inactive surface's source is never read and never planned.  Managed
host-rule blocks are spliced on the raw text, so CRLF or mixed line endings outside the
markers survive byte for byte.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config
from .runtime_hook_adapter import normalize_posix_target_root, posix_interpreter, project_posix_hook_command

CONFIG_KIND = "pwos-machine-sync-config"
SURFACES = ("host_rules", "statusline", "hooks", "skills", "mcp")
REQUIRED_LOCKED = frozenset({"schema_version", "kind", "security_locked_keys", "authority", "runtimes",
                             "forbid_external_push", "allowed_subcommands"})
ENFORCING_VALUES = frozenset({"hook_deny", "lint"})


class SyncRefusal(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# OS-agnostic path resolution
# ---------------------------------------------------------------------------

def resolve_target(raw: str, *, home: Optional[Path] = None, roots: Optional[Mapping[str, str]] = None) -> Path:
    """Resolve a config path template; ``~`` -> ``home`` (test seam) and ``{root_name}`` -> ``roots``.

    Only ``~``-relative and root-relative templates are accepted, so an absolute host path in
    config is refused (``ABSOLUTE_PATH_REFUSED``) and portability is enforced at the boundary.
    """
    template = os.path.expandvars(raw).replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", template) or template.startswith("/"):
        raise SyncRefusal("ABSOLUTE_PATH_REFUSED", raw)
    if template.startswith("~"):
        base = home if home is not None else Path.home()
        rest = template[1:].lstrip("/")
        return (base / rest) if rest else base
    for name, value in (roots or {}).items():
        template = template.replace("{" + name + "}", str(value).replace("\\", "/"))
    if "{" in template:
        raise SyncRefusal("PATH_TEMPLATE_UNRESOLVED", raw)
    return Path(template)


def normalize_for_compare(path: Path) -> str:
    """Comparable path key: POSIX separators, no trailing slash, casefolded only on Windows."""
    text = path.as_posix().rstrip("/")
    return text.lower() if os.name == "nt" else text


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_raw_text(path: Path) -> str:
    """Decode a file without newline translation (``read_text`` would turn CRLF into LF)."""
    return path.read_bytes().decode("utf-8")


def active_surfaces(cfg: Mapping[str, Any]) -> List[str]:
    """The single active-surface list shared by resolve-plan, probe and plan_sync (canonical order)."""
    raw = cfg.get("surfaces", list(SURFACES))
    if not isinstance(raw, list) or not raw or not all(isinstance(x, str) for x in raw):
        raise SyncRefusal("SURFACES_INVALID", "surfaces must be a non-empty list of surface names")
    unknown = sorted(set(raw) - set(SURFACES))
    if unknown:
        raise SyncRefusal("SURFACE_UNKNOWN", ",".join(unknown))
    return [name for name in SURFACES if name in set(raw)]


# ---------------------------------------------------------------------------
# Surface 1: host-rule managed blocks
# ---------------------------------------------------------------------------

def render_host_rule_block(source: Mapping[str, Any], runtime: str, markers: Mapping[str, str]) -> str:
    """Pure render of one runtime's managed block (no clock, LF only)."""
    raw = canonical_json(source)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    lines = [f"# Host rules projected for {runtime}", "",
             "Enforcement values: " + ", ".join(sorted(source.get("enforcement_values", {}))), ""]
    for rule in source.get("rules", []):
        value = rule.get("enforcement", {}).get(runtime, "absent")
        lines += [f"## {rule['title']}", "", f"Rule id: `{rule['id']}`", "", str(rule.get("body", "")).strip(), "",
                  f"Enforcement in this runtime: `{value}`", ""]
    body = "\n".join(lines).rstrip("\n")
    return f"{markers['begin']} sha256={digest} -->\n{body}\n{markers['end']}\n"


def classify_existing(text: str, markers: Mapping[str, str]) -> str:
    begins = text.count(markers["begin"])
    ends = text.count(markers["end"])
    if begins == 0 and ends == 0:
        return "no_markers"
    if begins == 1 and ends == 1 and text.index(markers["begin"]) < text.index(markers["end"]):
        return "single_block"
    return "malformed"


def _block_newline(existing: str, start: int) -> str:
    """Line ending used by the existing managed block (the one ending its BEGIN line)."""
    nl = existing.find("\n", start)
    return "\r\n" if nl > start and existing[nl - 1] == "\r" else "\n"


def splice_block(existing: str, block: str, markers: Mapping[str, str]) -> Tuple[str, str]:
    """Return (action, new_text); every byte outside the managed markers is preserved verbatim.

    ``existing`` must be the raw text (see :func:`read_raw_text`).  The managed region runs from the
    first byte of the BEGIN marker to the last byte of the END marker; whatever follows the END
    marker (CRLF, LF or nothing at end of file) belongs to the owner and is kept.  Lines inside the
    block use the line ending the existing BEGIN line already uses, so a CRLF file stays CRLF and
    re-planning after a write is ``unchanged``.
    """
    if not existing:
        return "create", block
    state = classify_existing(existing, markers)
    if state == "no_markers":
        return "refuse_unmanaged", existing
    if state == "malformed":
        return "refuse_malformed", existing
    start = existing.index(markers["begin"])
    end = existing.index(markers["end"]) + len(markers["end"])
    body = block[:-1] if block.endswith("\n") else block
    nl = _block_newline(existing, start)
    rendered = body if nl == "\n" else body.replace("\n", nl)
    new_text = existing[:start] + rendered + existing[end:]
    return ("unchanged" if new_text == existing else "replace"), new_text


def coverage_findings(source: Mapping[str, Any], runtimes: Sequence[str]) -> List[str]:
    """Rule coverage notices (never change exit codes)."""
    findings: List[str] = []
    for rule in source.get("rules", []):
        enforcement = rule.get("enforcement", {})
        enforcing = [rt for rt in runtimes if enforcement.get(rt) in ENFORCING_VALUES]
        for rt in runtimes:
            if rt not in enforcement:
                findings.append(f"ENFORCEMENT_UNDECLARED:{rule['id']}:{rt}")
        if not enforcing:
            findings.append(f"UNENFORCED_EVERYWHERE:{rule['id']}")
        elif len(enforcing) == 1:
            findings.append(f"SINGLE_RUNTIME_ENFORCEMENT:{rule['id']}:{enforcing[0]}")
        if not str(rule.get("unreached", "")).strip():
            findings.append(f"UNREACHED_UNDECLARED:{rule['id']}")
    return findings


# ---------------------------------------------------------------------------
# Surface 2: statusline / HUD settings subset
# ---------------------------------------------------------------------------

def nested_mismatches(actual: Any, required: Any, prefix: str = "") -> List[str]:
    """Dotted paths where ``actual`` is missing or differs from the ``required`` subset."""
    if isinstance(required, Mapping):
        if not isinstance(actual, Mapping):
            return [prefix or "<root>"]
        out: List[str] = []
        for key, value in required.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in actual:
                out.append(path)
            else:
                out.extend(nested_mismatches(actual[key], value, path))
        return out
    return [] if actual == required else [prefix or "<root>"]


# ---------------------------------------------------------------------------
# Surface 3: hooks
# ---------------------------------------------------------------------------

def canonical_hook_entry(entry: Mapping[str, Any]) -> Dict[str, Any]:
    ordered: Dict[str, Any] = {}
    if "matcher" in entry:
        ordered["matcher"] = entry["matcher"]
    for key in sorted(k for k in entry if k != "matcher"):
        ordered[key] = entry[key]
    return ordered


def render_hook_projection(registry: Mapping[str, Any], runtime: str, *, target_root: Optional[str] = None,
                           interpreter_override: Optional[str] = None) -> str:
    """Render the runtime's hook file text from the neutral registry (stable bytes)."""
    events: Dict[str, List[Dict[str, Any]]] = {}
    for hook in registry.get("hooks", []):
        if runtime not in hook.get("runtimes", []):
            continue
        entry = {k: v for k, v in hook.items() if k not in {"runtimes", "event"}}
        if isinstance(entry.get("command"), str):
            try:
                entry["command"] = project_posix_hook_command(
                    entry["command"], target_root=target_root, interpreter_override=interpreter_override,
                )
            except ValueError as exc:
                raise SyncRefusal("HOOK_PROJECTION_INVALID", str(exc)) from exc
        events.setdefault(str(hook["event"]), []).append(canonical_hook_entry(entry))
    doc = {"hooks": {event: events[event] for event in sorted(events)}}
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def _configured_hooks(registry: Mapping[str, Any], runtime: str, cfg: Mapping[str, Any]) -> str:
    return render_hook_projection(registry, runtime, target_root=cfg.get("target_root"),
                                  interpreter_override=cfg.get("interpreter_override"))


def required_policy_gaps(registry: Mapping[str, Any], runtimes: Sequence[str]) -> List[str]:
    gaps: List[str] = []
    for policy in registry.get("required_policies", []):
        ids = set(policy.get("satisfied_by", [policy.get("id")]))
        for rt in runtimes:
            if not any(h.get("id") in ids and rt in h.get("runtimes", []) for h in registry.get("hooks", [])):
                gaps.append(f"REQUIRED_POLICY_MISSING:{policy.get('id')}:{rt}")
    return gaps


# ---------------------------------------------------------------------------
# Surface 4: skills / agents
# ---------------------------------------------------------------------------

def skill_package_digest(root: Path, *, max_files: int = 128, max_depth: int = 16,
                         max_file_bytes: int = 1 << 20, skip_dirs: Sequence[str] = ("__pycache__",)) -> Dict[str, Any]:
    """Digest of a package directory: sorted ``[relpath, sha256]`` manifest; links are refused."""
    if root.is_symlink():
        raise SyncRefusal("PACKAGE_LINK_REFUSED", root.name)
    entries: List[List[str]] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in skip_dirs for part in rel.parts):
            continue
        if path.is_symlink():
            raise SyncRefusal("PACKAGE_LINK_REFUSED", rel.as_posix())
        if len(rel.parts) > max_depth:
            raise SyncRefusal("PACKAGE_TOO_DEEP", rel.as_posix())
        if path.is_file():
            if path.stat().st_size > max_file_bytes:
                raise SyncRefusal("PACKAGE_FILE_TOO_LARGE", rel.as_posix())
            entries.append([rel.as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()])
            if len(entries) > max_files:
                raise SyncRefusal("PACKAGE_TOO_MANY_FILES", root.name)
    manifest = {"algorithm": "pwos-skill-manifest-v1", "entries": entries}
    return {"digest": sha256_text(canonical_json(manifest)), "files": len(entries)}


# ---------------------------------------------------------------------------
# Surface 5: MCP catalog
# ---------------------------------------------------------------------------

def normalize_mcp_servers(doc: Mapping[str, Any], servers_key: str = "mcpServers") -> Dict[str, Dict[str, Any]]:
    """Reduce a runtime MCP config to ``{name: {command, args, env_keys}}`` (values of env never kept)."""
    servers = doc.get(servers_key, {})
    if not isinstance(servers, Mapping):
        raise SyncRefusal("MCP_CONFIG_INVALID", servers_key)
    out: Dict[str, Dict[str, Any]] = {}
    for name, spec in servers.items():
        if not isinstance(spec, Mapping):
            raise SyncRefusal("MCP_CONFIG_INVALID", str(name))
        out[str(name)] = {
            "command": spec.get("command", spec.get("url", "")),
            "args": list(spec.get("args", [])),
            "env_keys": sorted((spec.get("env") or {}).keys()),
        }
    return out


# ---------------------------------------------------------------------------
# Probe / audit
# ---------------------------------------------------------------------------

def _read_json(path: Path) -> Any:
    def unique(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise SyncRefusal("JSON_DUPLICATE_KEY", path.name)
        return obj

    def nonfinite(token: str) -> Any:
        raise SyncRefusal("JSON_NONFINITE", f"{path.name}:{token}")

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique, parse_constant=nonfinite)


def _runtime_paths(cfg: Mapping[str, Any], home: Optional[Path]) -> Dict[str, Dict[str, Path]]:
    roots = {"repo_root": str(Path(cfg.get("repo_root", ".")))}
    out: Dict[str, Dict[str, Path]] = {}
    for rt in cfg["runtimes"]:
        spec = cfg["runtime_targets"].get(rt)
        if not isinstance(spec, Mapping):
            raise SyncRefusal("RUNTIME_TARGET_MISSING", rt)
        out[rt] = {k: resolve_target(str(v), home=home, roots=roots) for k, v in spec.items() if isinstance(v, str)}
    return out


def _skill_roots(cfg: Mapping[str, Any], rt: str, home: Optional[Path]) -> List[Path]:
    raw = cfg["runtime_targets"][rt].get("skills")
    if raw is None:
        return []
    locations = [raw] if isinstance(raw, str) else raw
    if not isinstance(locations, list) or not locations or not all(
            isinstance(item, str) and item.strip() for item in locations):
        raise SyncRefusal("SKILL_TARGET_INVALID", rt)
    root = Path(cfg.get("repo_root", ".")).resolve()
    return [root / resolve_target(location, home=home, roots={"repo_root": str(root)}) for location in locations]


def probe(cfg: Mapping[str, Any], *, home: Optional[Path] = None) -> Dict[str, Any]:
    """Read-only measurement of every active surface for every runtime.

    Measurement completeness is tracked per surface and per runtime, separately from drift: any
    ``not_run`` entry makes ``parity_status`` ``not_measured`` (or ``drifted`` when drift was also
    seen), so a missing source can never be reported as ``in_sync``.
    """
    repo_root = Path(cfg.get("repo_root", "."))
    enabled = active_surfaces(cfg)
    paths = _runtime_paths(cfg, home)
    runtimes: List[str] = list(cfg["runtimes"])
    sources = cfg["sources"]
    markers = cfg["host_rules"]["markers"]
    surfaces: Dict[str, Any] = {}
    drift: List[str] = []
    not_measured: List[str] = []

    def load_source(key: str) -> Optional[Any]:
        p = repo_root / sources[key]
        return _read_json(p) if p.is_file() else None

    def skip(surface: str, reason: str, runtime: Optional[str] = None) -> Dict[str, Any]:
        not_measured.append(f"{surface}:{runtime}:{reason}" if runtime else f"{surface}:{reason}")
        return {"status": "not_run", "blocked_by": reason}

    if "host_rules" in enabled:
        src = load_source("host_rules")
        if src is None:
            surfaces["host_rules"] = skip("host_rules", "host_rule_source_missing")
        elif not src.get("rules") or not runtimes:
            raise SyncRefusal("SOURCE_HAS_NO_RULES" if not src.get("rules") else "SOURCE_HAS_NO_RUNTIMES")
        else:
            per: Dict[str, Any] = {}
            for rt in runtimes:
                target = paths[rt].get("instructions")
                block = render_host_rule_block(src, rt, markers)
                if target is None:
                    per[rt] = skip("host_rules", "runtime_has_no_instructions_target", rt)
                    continue
                if not target.is_file():
                    per[rt] = "PROJECTION_ABSENT"
                else:
                    action, _ = splice_block(read_raw_text(target), block, markers)
                    per[rt] = {"unchanged": "ok", "replace": "PROJECTION_DRIFT"}.get(action, "PROJECTION_UNMANAGED")
                if per[rt] != "ok":
                    drift.append(f"host_rules:{per[rt]}:{rt}")
            surfaces["host_rules"] = {"status": "measured", "runtimes": per,
                                      "coverage_findings": coverage_findings(src, runtimes)}

    if "statusline" in enabled:
        contract = cfg.get("statusline", {})
        per = {}
        for rt in runtimes:
            required = contract.get(rt)
            target = paths[rt].get("settings")
            if required is None:
                per[rt] = skip("statusline", "no_statusline_contract", rt)
                continue
            if target is None:
                per[rt] = skip("statusline", "runtime_has_no_settings_target", rt)
                continue
            if not target.is_file():
                per[rt] = {"ok": False, "missing": ["<settings file>"]}
            else:
                missing = nested_mismatches(_read_json(target), required)
                per[rt] = {"ok": not missing, "missing": missing}
            if not per[rt].get("ok", True):
                drift.append(f"statusline_drift:{rt}:{','.join(per[rt]['missing'])}")
        surfaces["statusline"] = {"status": "measured", "runtimes": per}

    if "hooks" in enabled:
        registry = load_source("hook_registry")
        if registry is None:
            surfaces["hooks"] = skip("hooks", "hook_registry_missing")
        else:
            per = {}
            for rt in runtimes:
                target = paths[rt].get("hooks")
                expected = _configured_hooks(registry, rt, cfg)
                if target is None:
                    per[rt] = skip("hooks", "runtime_has_no_hooks_target", rt)
                    continue
                if not target.is_file():
                    per[rt] = "PROJECTION_ABSENT"
                else:
                    per[rt] = "ok" if normalize_newlines(read_raw_text(target)) == expected else "PROJECTION_DRIFT"
                if per[rt] != "ok":
                    drift.append(f"hooks:{per[rt]}:{rt}")
            gaps = required_policy_gaps(registry, runtimes)
            drift.extend(f"hooks:{g}" for g in gaps)
            surfaces["hooks"] = {"status": "measured", "runtimes": per, "policy_gaps": gaps}

    if "skills" in enabled:
        canonical_root = repo_root / sources["skills_root"]
        if not canonical_root.is_dir():
            surfaces["skills"] = skip("skills", "skills_root_missing")
        else:
            canonical = {p.name: skill_package_digest(p, **cfg.get("skill_limits", {}))["digest"]
                         for p in sorted(canonical_root.iterdir()) if p.is_dir() and not p.is_symlink()}
            per = {}
            for rt in runtimes:
                skill_roots = _skill_roots(cfg, rt, home)
                if not skill_roots:
                    per[rt] = skip("skills", "runtime_has_no_skill_root", rt)
                    continue
                missing, drifted, orphaned = set(), set(), set()
                for root in skill_roots:
                    for name, digest in canonical.items():
                        pkg = root / name
                        if not pkg.is_dir():
                            missing.add(name)
                        elif not pkg.samefile(canonical_root / name) and (
                            skill_package_digest(pkg, **cfg.get("skill_limits", {}))["digest"] != digest
                        ):
                            drifted.add(name)
                    if root.is_dir():
                        orphaned.update(p.name for p in root.iterdir() if p.is_dir() and p.name not in canonical)
                per[rt] = {"ok": not (missing or drifted), "missing": sorted(missing),
                           "drifted": sorted(drifted), "orphaned": sorted(orphaned), "roots": len(skill_roots)}
                if missing or drifted:
                    drift.append(f"skills:{rt}:missing={len(missing)}:drifted={len(drifted)}")
            surfaces["skills"] = {"status": "measured", "canonical_count": len(canonical), "runtimes": per}

    if "mcp" in enabled:
        catalog_doc = load_source("mcp_catalog")
        if catalog_doc is None:
            surfaces["mcp"] = skip("mcp", "mcp_catalog_missing")
        else:
            catalog = normalize_mcp_servers(catalog_doc)
            per = {}
            for rt in runtimes:
                target = paths[rt].get("mcp")
                if target is None:
                    per[rt] = skip("mcp", "runtime_has_no_mcp_target", rt)
                    continue
                if not target.is_file():
                    per[rt] = "PROJECTION_ABSENT"
                else:
                    key = cfg["runtime_targets"][rt].get("mcp_servers_key", "mcpServers")
                    per[rt] = "ok" if normalize_mcp_servers(_read_json(target), key) == catalog else "PROJECTION_DRIFT"
                if per[rt] != "ok":
                    drift.append(f"mcp:{per[rt]}:{rt}")
            surfaces["mcp"] = {"status": "measured", "runtimes": per}

    for name, result in surfaces.items():
        partial = any(isinstance(v, dict) and v.get("status") == "not_run" for v in (result.get("runtimes") or {}).values())
        if result.get("status") == "measured" and partial:
            result["status"] = "partially_measured"
    complete = not not_measured
    status = "drifted" if drift else ("in_sync" if complete else "not_measured")
    return {"parity_status": status, "drift_reasons": drift, "surfaces": surfaces,
            "measurement": {"complete": complete, "active_surfaces": enabled, "not_measured": not_measured,
                            "per_surface": {name: result["status"] for name, result in surfaces.items()}}}


# ---------------------------------------------------------------------------
# Sync (dry-run by default)
# ---------------------------------------------------------------------------

def _atomic_write(target: Path, text: str, stamp: str) -> Optional[str]:
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if target.exists():
        backup_path = target.with_name(f"{target.name}.bak-{stamp}")
        backup_path.write_bytes(target.read_bytes())
        backup = backup_path.name
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    tmp.write_bytes(text.encode("utf-8"))  # bytes as planned: no newline translation on any OS
    os.replace(tmp, target)
    return backup


def plan_sync(cfg: Mapping[str, Any], *, home: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Compute host-rule, hook, statusline and MCP writes; refusals are reported per target, never forced.

    Only :func:`active_surfaces` are planned and only their sources are read.  Skill packages are
    measured by :func:`probe` but never copied here: a package copy is a distribution decision owned
    by the operator, so drift is reported, not auto-resolved.
    """
    repo_root = Path(cfg.get("repo_root", "."))
    enabled = set(active_surfaces(cfg))
    paths = _runtime_paths(cfg, home)
    markers = cfg["host_rules"]["markers"]
    actions: List[Dict[str, Any]] = []

    def source(key: str, surface: str) -> Optional[Any]:
        if surface not in enabled:
            return None
        path = repo_root / cfg["sources"][key]
        return _read_json(path) if path.is_file() else None

    rules = source("host_rules", "host_rules")
    registry = source("hook_registry", "hooks")
    catalog_doc = source("mcp_catalog", "mcp")
    for rt in cfg["runtimes"]:
        if rules is not None and paths[rt].get("instructions") is not None:
            target = paths[rt]["instructions"]
            existing = read_raw_text(target) if target.is_file() else ""
            action, text = splice_block(existing, render_host_rule_block(rules, rt, markers), markers)
            actions.append({"surface": "host_rules", "runtime": rt, "target": target, "action": action, "text": text})
        if registry is not None and paths[rt].get("hooks") is not None:
            target = paths[rt]["hooks"]
            text = _configured_hooks(registry, rt, cfg)
            current = normalize_newlines(read_raw_text(target)) if target.is_file() else None
            action = "create" if current is None else ("unchanged" if current == text else "replace")
            actions.append({"surface": "hooks", "runtime": rt, "target": target, "action": action, "text": text})
        settings_target = paths[rt].get("settings")
        required = cfg.get("statusline", {}).get(rt) if "statusline" in enabled else None
        if required is not None and settings_target is not None:
            current_doc = _read_json(settings_target) if settings_target.is_file() else {}
            merged = _merge_required(current_doc, required)
            text = json.dumps(merged, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            action = "create" if not settings_target.is_file() else ("unchanged" if not nested_mismatches(current_doc, required) else "replace")
            actions.append({"surface": "statusline", "runtime": rt, "target": settings_target, "action": action, "text": text})
        mcp_target = paths[rt].get("mcp")
        if catalog_doc is not None and mcp_target is not None:
            key = cfg["runtime_targets"][rt].get("mcp_servers_key", "mcpServers")
            current_doc = _read_json(mcp_target) if mcp_target.is_file() else {}
            projected = _project_mcp(current_doc, catalog_doc, key)
            text = json.dumps(projected, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            same = mcp_target.is_file() and normalize_mcp_servers(current_doc, key) == normalize_mcp_servers(catalog_doc)
            action = "create" if not mcp_target.is_file() else ("unchanged" if same else "replace")
            actions.append({"surface": "mcp", "runtime": rt, "target": mcp_target, "action": action, "text": text})
    return actions


def _merge_required(current: Any, required: Any) -> Any:
    if isinstance(required, Mapping) and isinstance(current, Mapping):
        out = dict(current)
        for key, value in required.items():
            out[key] = _merge_required(current.get(key), value)
        return out
    return required


def _project_mcp(current: Mapping[str, Any], catalog: Mapping[str, Any], key: str) -> Dict[str, Any]:
    """Catalog servers win; env values already present in the runtime file are kept (never overwritten)."""
    existing = current.get(key, {}) if isinstance(current.get(key, {}), Mapping) else {}
    servers: Dict[str, Any] = {}
    for name, spec in catalog.get("mcpServers", {}).items():
        merged = {k: v for k, v in spec.items() if k != "env"}
        env = dict(spec.get("env") or {})
        prior_env = (existing.get(name) or {}).get("env") or {}
        for env_key in env:
            if env_key in prior_env:
                env[env_key] = prior_env[env_key]
        if env:
            merged["env"] = env
        servers[name] = merged
    out = {k: v for k, v in current.items() if k != key}
    out[key] = servers
    return out


def apply_sync(actions: Sequence[Mapping[str, Any]], *, execute: bool) -> List[Dict[str, Any]]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = []
    for act in actions:
        row = {"surface": act["surface"], "runtime": act["runtime"], "target": Path(act["target"]).name,
               "action": act["action"], "written": False, "backup": None}
        if execute and act["action"] in ("create", "replace"):
            row["backup"] = _atomic_write(Path(act["target"]), str(act["text"]), stamp)
            row["written"] = True
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def load_config(config_json: Any, input_json: Any = None, set_pairs: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    cfg = resolve_locked_config(config_json, input_json, set_pairs, expected_kind=CONFIG_KIND, allow_new_top_keys=("execute",))
    missing = REQUIRED_LOCKED - set(cfg["security_locked_keys"])
    if missing:
        raise SyncRefusal("CONFIG_INVALID", "security_locked_keys missing " + ",".join(sorted(missing)))
    max_set = int(cfg.get("max_manual_overrides", 2))
    if len(set_pairs or ()) > max_set:
        raise SyncRefusal("MAX_OVERRIDES_EXCEEDED", str(max_set))
    if cfg.get("forbid_external_push") is not True:
        raise SyncRefusal("CONFIG_INVALID", "forbid_external_push must be true")
    try:
        if cfg.get("target_root") is not None:
            normalize_posix_target_root(cfg["target_root"])
        if cfg.get("interpreter_override") is not None:
            posix_interpreter(cfg["interpreter_override"])
    except ValueError as exc:
        raise SyncRefusal("CONFIG_INVALID", str(exc)) from exc
    return cfg


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos machine-sync", description=__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    parser.add_argument("command", choices=("resolve-plan", "audit", "verify-parity", "sync"))
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json")
        cfg = load_config(args.config_json, args.input_json, args.manual_set)
        if args.command not in cfg["allowed_subcommands"]:
            raise SyncRefusal("SUBCOMMAND_FORBIDDEN", args.command)
        home = Path(cfg["home_override"]) if cfg.get("home_override") else None
        receipt: Dict[str, Any] = {"schema_version": 1, "kind": "pwos-machine-sync-receipt", "subcommand": args.command,
                                   "authority": cfg["authority"], "os_name": os.name,
                                   "config_sha256": cfg["_config_provenance"]["effective_sha256"]}
        code = 0
        surfaces = active_surfaces(cfg)
        if args.command == "resolve-plan":
            receipt["runtimes"] = sorted(cfg["runtimes"])
            receipt["surfaces"] = surfaces
        elif args.command in ("audit", "verify-parity"):
            receipt.update(probe(cfg, home=home))
            if args.command == "verify-parity" and receipt["parity_status"] != "in_sync":
                code = 1  # drifted OR not fully measured: fail closed
        else:
            execute = cfg.get("execute") is True
            receipt["dry_run"] = not execute
            receipt["actions"] = apply_sync(plan_sync(cfg, home=home), execute=execute)
        receipt["receipt_sha256"] = sha256_text(canonical_json(receipt))
        print(json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True))
        return code
    except (ConfigRefusal, SyncRefusal) as exc:
        print(json.dumps({"kind": "pwos-machine-sync-refusal", "refusal_code": exc.code, "detail": exc.detail}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
