# SPDX-License-Identifier: Apache-2.0
"""Zero-hardcoding lint and runtime-prefixed hook sprawl lint.

Two deterministic, stdlib-only checks share one config-json/input-json/--set CLI:

``hardcode`` (Python AST over the configured source roots)
    ``HC001_ABSOLUTE_PATH``    string literal that is an absolute host path
    ``HC002_NETWORK_ENDPOINT`` URL or IPv4 literal that is not loopback / documentation range
    ``HC003_EMAIL_LITERAL``    e-mail address literal
    ``HC004_CREDENTIAL_LITERAL`` non-empty string assigned to a secret-shaped name
    ``HC005_CLI_LAYERS_MISSING`` an argparse CLI in ``cli_scope`` lacks ``--config-json``,
                                ``--input-json`` and ``--set``

``hook-sprawl`` (file names and bodies under the configured hook roots)
    ``HS001_RUNTIME_PREFIXED_DUPLICATE`` the same hook exists once per runtime prefix
                                         (``<runtime>_<stem>``) instead of one neutral hook
                                         plus a thin adapter
    ``HS002_IDENTICAL_BODY``             two hook files have byte-identical normalized bodies

Scope completeness (both checks): every configured root is required unless it is listed in
the check's ``optional_roots``.  A required root that is absent (``SC001_REQUIRED_ROOT_MISSING``)
or that holds no matching file (``SC002_REQUIRED_ROOT_EMPTY``), and a run that scanned zero
files while at least one root is required (``SC003_SCOPE_EMPTY``), are findings, so a wrong
``repo_root`` can never read as a clean result.  A scope made only of absent optional roots is a
valid empty scope and is reported as ``scope.empty_optional_scope``.  ``repo_root`` that is not a
directory is refused (``REPO_ROOT_MISSING``).

``HC006_CLI_RESOLVER_BYPASS``: an argparse CLI in ``cli_scope`` must resolve its layers through
``config_loader.resolve_locked_config`` (schema, kind and locked-key checks); calling the legacy
``load_layered_config`` instead is reported, so every delegated command shares one resolver.

Suppression is explicit and reviewable: a config ``allow`` entry
``{"path_glob": ..., "code": ..., "reason": ...}`` or an inline
``# pwos: allow-hardcode HCxxx <reason>`` pragma on the reported line.  A pragma
without a reason is itself reported (``HC000_PRAGMA_REASON_REQUIRED``).

Exit codes: 0 clean, 1 findings, 2 refused configuration.
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import ipaddress
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config

CONFIG_KIND = "pwos-zero-hardcoding-lint-config"

WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[\\/][^\s]*[\\/]")
DEFAULT_POSIX_ROOTS = ("home", "Users", "mnt", "opt", "srv", "var", "tmp", "etc", "root", "Volumes", "media")
URL_RE = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://([^/\s:'\"]+)")
IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
SECRET_NAME_RE = re.compile(r"(?:^|_)(?:token|secret|password|passwd|api_?key|credentials?|bearer)$", re.IGNORECASE)
PRAGMA_RE = re.compile(r"#\s*pwos:\s*allow-hardcode\s+(HC\d{3}\w*)?\s*(.*)$")
CLI_LAYER_FLAGS = ("--config-json", "--input-json", "--set")
CANONICAL_RESOLVER = "resolve_locked_config"
LEGACY_RESOLVERS = frozenset({"load_layered_config"})


class LintFinding(dict):
    """A finding is a plain dict so it serializes without adapters."""


def _finding(path: str, line: int, code: str, excerpt: str) -> LintFinding:
    return LintFinding(path=path, line=line, code=code, excerpt=excerpt[:160])


def _is_loopback_or_doc_host(host: str, safe_hosts: Iterable[str]) -> bool:
    host = host.strip("[]").lower()
    if host in {h.lower() for h in safe_hosts}:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_unspecified:
        return True
    doc_nets = ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")
    return any(ip in ipaddress.ip_network(net) for net in doc_nets)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _target_names(node: ast.AST) -> List[str]:
    names: List[str] = []
    targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
    for tgt in targets:
        if isinstance(tgt, ast.Name):
            names.append(tgt.id)
        elif isinstance(tgt, ast.Attribute):
            names.append(tgt.attr)
    return names


def _called_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _posix_abs_re(roots: Iterable[str]) -> "re.Pattern[str]":
    alternatives = "|".join(re.escape(r) for r in roots)
    return re.compile(rf"^/(?:{alternatives})/[^\s]+")


def lint_python_source(rel_path: str, text: str, *, safe_hosts: Iterable[str] = ("localhost",),
                       check_cli_layers: bool = False,
                       posix_roots: Iterable[str] = DEFAULT_POSIX_ROOTS) -> List[LintFinding]:
    """Lint one Python source string; returns unsuppressed and pragma findings.

    Only host-root absolute paths (``/home/...``, ``C:\\...``) count as HC001, so HTTP route
    literals such as ``/api/health`` are not mistaken for filesystem paths.
    """
    posix_abs = _posix_abs_re(posix_roots)
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError as exc:
        return [_finding(rel_path, exc.lineno or 0, "HC999_SYNTAX_ERROR", str(exc))]
    lines = text.splitlines()
    docstrings = _docstring_nodes(tree)
    findings: List[LintFinding] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            value = node.value
            line = getattr(node, "lineno", 0)
            if WINDOWS_ABS_RE.match(value) or posix_abs.match(value):
                findings.append(_finding(rel_path, line, "HC001_ABSOLUTE_PATH", value))
            for host in URL_RE.findall(value):
                if not _is_loopback_or_doc_host(host, safe_hosts):
                    findings.append(_finding(rel_path, line, "HC002_NETWORK_ENDPOINT", value))
                    break
            else:
                for ip in IPV4_RE.findall(value):
                    if not _is_loopback_or_doc_host(ip, safe_hosts):
                        findings.append(_finding(rel_path, line, "HC002_NETWORK_ENDPOINT", value))
                        break
            if EMAIL_RE.search(value):
                findings.append(_finding(rel_path, line, "HC003_EMAIL_LITERAL", value))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            value_node = node.value
            if isinstance(value_node, ast.Constant) and isinstance(value_node.value, str) and value_node.value.strip():
                for name in _target_names(node):
                    if SECRET_NAME_RE.search(name):
                        findings.append(_finding(rel_path, node.lineno, "HC004_CREDENTIAL_LITERAL", f"{name} = <redacted>"))

    if check_cli_layers and "ArgumentParser" in text:
        uses_shared = "add_three_layer_cli_arguments" in text
        missing = [flag for flag in CLI_LAYER_FLAGS if f'"{flag}"' not in text and f"'{flag}'" not in text]
        parser_line = next((i for i, ln in enumerate(lines, 1) if "ArgumentParser" in ln), 1)
        if not uses_shared and missing:
            findings.append(_finding(rel_path, parser_line, "HC005_CLI_LAYERS_MISSING", ",".join(missing)))
        called = _called_names(tree)
        if CANONICAL_RESOLVER not in called:
            bypass = sorted(called.intersection(LEGACY_RESOLVERS))
            findings.append(_finding(rel_path, parser_line, "HC006_CLI_RESOLVER_BYPASS",
                                     ",".join(bypass) or f"{CANONICAL_RESOLVER} not called"))

    kept: List[LintFinding] = []
    for f in findings:
        src = lines[f["line"] - 1] if 0 < f["line"] <= len(lines) else ""
        pragma = PRAGMA_RE.search(src)
        if pragma and (pragma.group(1) is None or f["code"].startswith(pragma.group(1))):
            if not pragma.group(2).strip():
                kept.append(_finding(rel_path, f["line"], "HC000_PRAGMA_REASON_REQUIRED", src.strip()))
            continue
        kept.append(f)
    return kept


def _allowed(finding: Mapping[str, Any], allow: Sequence[Mapping[str, Any]]) -> bool:
    for entry in allow:
        if fnmatch.fnmatch(finding["path"], str(entry.get("path_glob", ""))) and finding["code"].startswith(str(entry.get("code", ""))):
            return True
    return False


def _str_list(settings: Mapping[str, Any], key: str, default: Sequence[str]) -> List[str]:
    value = settings.get(key, list(default))
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigRefusal("SCOPE_INVALID", key)
    return list(value)


def _iter_files(root: Path, roots: Sequence[str], pattern: str, exclude_dirs: Iterable[str],
                keep: Any = None) -> Dict[str, List[Path]]:
    """Map each configured root to the matching files under it (absent root -> no key)."""
    excluded = set(exclude_dirs)
    out: Dict[str, List[Path]] = {}
    for sub in roots:
        base = (root / sub).resolve()
        if base != root and root not in base.parents:
            raise ConfigRefusal("SCOPE_ROOT_ESCAPES_REPO", sub)
        if base.is_file():
            out[sub] = [base] if keep is None or keep(base) else []
            continue
        if not base.is_dir():
            continue
        found = []
        for path in sorted(base.rglob(pattern)):
            if path.is_file() and not any(part in excluded for part in path.relative_to(root).parts):
                if keep is None or keep(path):
                    found.append(path)
        out[sub] = found
    return out


def scope_report(roots: Sequence[str], optional: Sequence[str],
                 by_root: Mapping[str, List[Path]]) -> Dict[str, Any]:
    """Measure scope completeness so an empty scan is never mistaken for a clean result."""
    unknown_optional = sorted(set(optional) - set(roots))
    if unknown_optional:
        raise ConfigRefusal("OPTIONAL_ROOT_NOT_IN_SCOPE", ",".join(unknown_optional))
    required = [r for r in roots if r not in set(optional)]
    findings: List[Dict[str, Any]] = []
    entries = []
    for sub in roots:
        present = sub in by_root
        count = len(by_root.get(sub, []))
        kind = "optional" if sub in set(optional) else "required"
        entries.append({"root": sub, "kind": kind, "present": present, "files": count})
        if kind == "required" and not present:
            findings.append({"code": "SC001_REQUIRED_ROOT_MISSING", "path": sub, "line": 0, "excerpt": sub})
        elif kind == "required" and count == 0:
            findings.append({"code": "SC002_REQUIRED_ROOT_EMPTY", "path": sub, "line": 0, "excerpt": sub})
    total = len({p for files in by_root.values() for p in files})
    if total == 0 and required:
        findings.append({"code": "SC003_SCOPE_EMPTY", "path": ".", "line": 0, "excerpt": ",".join(required)})
    return {"findings": findings, "entries": entries, "required": required,
            "empty_optional_scope": total == 0 and not required}


def _resolve_repo_root(repo_root: Path | str) -> Path:
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise ConfigRefusal("REPO_ROOT_MISSING", root.name)
    return root


def lint_hardcoding(repo_root: Path | str, settings: Mapping[str, Any]) -> Dict[str, Any]:
    root = _resolve_repo_root(repo_root)
    allow = list(settings.get("allow", []))
    for entry in allow:
        if not str(entry.get("reason", "")).strip():
            raise ConfigRefusal("ALLOW_REASON_REQUIRED", str(entry))
    cli_scope = list(settings.get("cli_scope", []))
    roots = _str_list(settings, "source_roots", ["src"])
    optional = _str_list(settings, "optional_roots", [])
    by_root = _iter_files(root, roots, "*.py", settings.get("exclude_dirs", ["__pycache__"]))
    scope = scope_report(roots, optional, by_root)
    findings: List[Dict[str, Any]] = list(scope["findings"])
    suppressed = 0
    files = sorted({p for found in by_root.values() for p in found})
    for path in files:
        rel = path.relative_to(root).as_posix()
        check_cli = any(fnmatch.fnmatch(rel, pat) for pat in cli_scope)
        for f in lint_python_source(rel, path.read_text(encoding="utf-8"), safe_hosts=settings.get("safe_hosts", ["localhost"]),
                                    check_cli_layers=check_cli,
                                    posix_roots=settings.get("posix_roots", DEFAULT_POSIX_ROOTS)):
            if _allowed(f, allow):
                suppressed += 1
            else:
                findings.append(dict(f))
    return {"check": "hardcode", "files_scanned": len(files), "finding_count": len(findings),
            "suppressed_count": suppressed, "findings": findings,
            "scope": {k: scope[k] for k in ("entries", "required", "empty_optional_scope")}}


def _normalized_body(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    kept = [ln.rstrip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "//"))]
    return hashlib.sha256("\n".join(kept).encode("utf-8")).hexdigest()


def lint_hook_sprawl(repo_root: Path | str, settings: Mapping[str, Any]) -> Dict[str, Any]:
    root = _resolve_repo_root(repo_root)
    prefixes = [str(p).lower() for p in settings.get("runtime_prefixes", [])]
    if not prefixes:
        raise ConfigRefusal("RUNTIME_PREFIXES_REQUIRED")
    suffixes = {s.lower() for s in settings.get("hook_suffixes", [".py", ".sh", ".ps1", ".js", ".cjs"])}
    roots = _str_list(settings, "hook_roots", [])
    optional = _str_list(settings, "optional_roots", [])
    by_root = _iter_files(root, roots, "*", settings.get("exclude_dirs", ["__pycache__"]),
                          keep=lambda p: p.suffix.lower() in suffixes)
    scope = scope_report(roots, optional, by_root)
    files = sorted({p for found in by_root.values() for p in found})
    by_stem: Dict[str, List[str]] = {}
    by_body: Dict[str, List[str]] = {}
    for path in files:
        rel = path.relative_to(root).as_posix()
        stem = path.stem.lower()
        for prefix in prefixes:
            for sep in ("_", "-"):
                if stem.startswith(prefix + sep):
                    by_stem.setdefault(stem[len(prefix) + 1:] + path.suffix.lower(), []).append(rel)
        by_body.setdefault(_normalized_body(path.read_bytes()), []).append(rel)
    threshold = int(settings.get("max_runtime_copies", 1))
    findings: List[Dict[str, Any]] = list(scope["findings"])
    for stem, rels in sorted(by_stem.items()):
        if len(rels) > threshold:
            findings.append({"code": "HS001_RUNTIME_PREFIXED_DUPLICATE", "neutral_stem": stem, "paths": sorted(rels)})
    for digest, rels in sorted(by_body.items()):
        if len(rels) > 1:
            findings.append({"code": "HS002_IDENTICAL_BODY", "body_sha256": digest, "paths": sorted(rels)})
    return {"check": "hook-sprawl", "files_scanned": len(files), "finding_count": len(findings), "findings": findings,
            "scope": {k: scope[k] for k in ("entries", "required", "empty_optional_scope")}}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos zero-hardcoding-lint", description=__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    parser.add_argument("check", choices=("hardcode", "hook-sprawl", "all"))
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json")
        cfg = resolve_locked_config(args.config_json, args.input_json, args.manual_set, expected_kind=CONFIG_KIND)
        root = Path(cfg["repo_root"])
        reports = []
        if args.check in ("hardcode", "all"):
            reports.append(lint_hardcoding(root, cfg["hardcode"]))
        if args.check in ("hook-sprawl", "all"):
            reports.append(lint_hook_sprawl(root, cfg["hook_sprawl"]))
    except ConfigRefusal as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}), file=sys.stderr)
        return 2
    total = sum(r["finding_count"] for r in reports)
    print(json.dumps({"ok": total == 0, "finding_count": total, "reports": reports,
                      "config_sha256": cfg["_config_provenance"]["effective_sha256"]}, ensure_ascii=False, indent=2))
    return 0 if total == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
