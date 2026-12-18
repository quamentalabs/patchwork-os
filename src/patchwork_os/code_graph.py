# SPDX-License-Identifier: Apache-2.0
"""Native pure-stdlib code graph: SQLite WAL + FTS5 over Python AST and plain-Markdown links.

The index answers three questions without Node, npm, a language server or any network
call: *where is a symbol defined*, *what does a file import or link to*, and *which
Markdown links are broken or use a non-portable wiki construct*.

Schema (one SQLite file, ``PRAGMA journal_mode=WAL``)::

    files(path PK, sha256, kind, bytes)
    symbols(id PK, path, name, qualname, kind, lineno, end_lineno, doc)
    edges(id PK, src_path, src_symbol, kind, target, lineno)
    portability(path, lineno, code, excerpt)
    symbol_fts  (FTS5 over name, qualname, path, doc; rowid == symbols.id)

Link existence is a filesystem fact, never an index fact: :func:`link_report` resolves every
relative Markdown link against ``repo_root`` at report time, so a link to ``LICENSE`` or
``pyproject.toml`` is valid whether or not ``include`` indexes that file, and a link that
escapes ``repo_root`` is reported as ``outside_root``.  Inline code spans (backticks) and fenced
blocks are examples, not links, and are skipped.  Read commands (``search``, ``links``,
``neighbors``) never create a database: a missing graph is refused with ``GRAPH_NOT_BUILT``.

Incremental rule: a file whose SHA-256 is unchanged keeps its rows; a changed file has
all of its rows replaced; a file that disappeared loses all of its rows.  When the
SQLite build lacks FTS5 the index still builds and :func:`search` falls back to a
``LIKE`` scan, reporting ``"engine": "like"`` instead of ``"fts5"``.

CLI (``config-json < input-json < --set``)::

    python -m patchwork_os.code_graph --config-json config/code_graph.example.json build
    python -m patchwork_os.code_graph --config-json ... --set query=resolve_locked search
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import json
import posixpath
import re
import sqlite3
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config

CONFIG_KIND = "pwos-code-graph-config"
SCHEMA_VERSION = 1

MD_LINK_RE = re.compile(r"(?<!!)\[([^\]\n]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
WIKILINK_RE = re.compile(r"\[\[[^\]\n]+\]\]")
VAULT_URI_RE = re.compile(r"\bobsidian://", re.IGNORECASE)
EXTERNAL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
INLINE_CODE_RE = re.compile(r"(`+)(.+?)\1")
FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")

DDL = (
    "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, kind TEXT NOT NULL, bytes INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS symbols(id INTEGER PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL, qualname TEXT NOT NULL, kind TEXT NOT NULL, lineno INTEGER NOT NULL, end_lineno INTEGER NOT NULL, doc TEXT NOT NULL DEFAULT '')",
    "CREATE INDEX IF NOT EXISTS symbols_path ON symbols(path)",
    "CREATE INDEX IF NOT EXISTS symbols_name ON symbols(name)",
    "CREATE TABLE IF NOT EXISTS edges(id INTEGER PRIMARY KEY, src_path TEXT NOT NULL, src_symbol TEXT NOT NULL, kind TEXT NOT NULL, target TEXT NOT NULL, lineno INTEGER NOT NULL)",
    "CREATE INDEX IF NOT EXISTS edges_src ON edges(src_path)",
    "CREATE INDEX IF NOT EXISTS edges_target ON edges(target)",
    "CREATE TABLE IF NOT EXISTS portability(path TEXT NOT NULL, lineno INTEGER NOT NULL, code TEXT NOT NULL, excerpt TEXT NOT NULL)",
)


class CodeGraphError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def fts5_available(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._pwos_fts_probe USING fts5(x)")
        conn.execute("DROP TABLE IF EXISTS temp._pwos_fts_probe")
        return True
    except sqlite3.OperationalError:
        return False


def open_graph(db_path: Path | str) -> sqlite3.Connection:
    """Open (or create) the graph database in WAL mode with the canonical schema."""
    path = Path(db_path)
    if str(db_path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    conn.execute("PRAGMA foreign_keys=ON")
    for stmt in DDL:
        conn.execute(stmt)
    has_fts = fts5_available(conn)
    if has_fts:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS symbol_fts USING fts5(name, qualname, path, doc, tokenize='unicode61')"
        )
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('journal_mode', ?)", (str(mode),))
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('fts5', ?)", ("1" if has_fts else "0",))
    conn.commit()
    return conn


def open_existing_graph(db_path: Path | str) -> sqlite3.Connection:
    """Open a graph that ``build`` already created; never creates a file or a directory."""
    path = Path(db_path)
    if not path.is_file():
        raise CodeGraphError("GRAPH_NOT_BUILT", path.name)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise CodeGraphError("GRAPH_INVALID", type(exc).__name__) from None
    if not row or row[0] != str(SCHEMA_VERSION):
        conn.close()
        raise CodeGraphError("GRAPH_SCHEMA_MISMATCH", str(row[0]) if row else "missing")
    return conn


def _has_fts(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM meta WHERE key='fts5'").fetchone()
    return bool(row and row[0] == "1")


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def extract_python(rel_path: str, text: str) -> Dict[str, List[Dict[str, Any]]]:
    """Return module/class/function symbols and import edges for one Python source."""
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError as exc:
        return {"symbols": [], "edges": [], "errors": [{"code": "PY_SYNTAX_ERROR", "lineno": exc.lineno or 0}]}
    module_name = rel_path[:-3].replace("/", ".") if rel_path.endswith(".py") else rel_path
    lines = text.count("\n") + 1
    symbols: List[Dict[str, Any]] = [{
        "name": module_name.rsplit(".", 1)[-1], "qualname": module_name, "kind": "module",
        "lineno": 1, "end_lineno": lines, "doc": (ast.get_docstring(tree) or "").strip()[:500],
    }]
    edges: List[Dict[str, Any]] = []

    def visit(node: ast.AST, prefix: str, in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if isinstance(child, ast.ClassDef):
                    kind = "class"
                elif in_class:
                    kind = "method"
                else:
                    kind = "async_function" if isinstance(child, ast.AsyncFunctionDef) else "function"
                qual = f"{prefix}.{child.name}"
                symbols.append({
                    "name": child.name, "qualname": qual, "kind": kind, "lineno": child.lineno,
                    "end_lineno": getattr(child, "end_lineno", child.lineno) or child.lineno,
                    "doc": (ast.get_docstring(child) or "").strip()[:500],
                })
                visit(child, qual, isinstance(child, ast.ClassDef))
            elif isinstance(child, ast.Import):
                for alias in child.names:
                    edges.append({"src_symbol": prefix, "kind": "import", "target": alias.name, "lineno": child.lineno})
            elif isinstance(child, ast.ImportFrom):
                base = "." * child.level + (child.module or "")
                for alias in child.names:
                    edges.append({"src_symbol": prefix, "kind": "import", "target": f"{base}:{alias.name}", "lineno": child.lineno})
            else:
                visit(child, prefix, in_class)

    visit(tree, module_name, False)
    return {"symbols": symbols, "edges": edges, "errors": []}


def _strip_fenced_code(lines: Sequence[str]) -> List[tuple[int, str]]:
    kept: List[tuple[int, str]] = []
    fence: Optional[str] = None
    for idx, line in enumerate(lines, start=1):
        opener = FENCE_RE.match(line)
        if opener:
            mark = opener.group(1)
            if fence is None:
                fence = mark
                continue
            if mark[0] == fence[0] and len(mark) >= len(fence):
                fence = None
                continue
        if fence is None:
            kept.append((idx, line))
    return kept


def strip_inline_code(line: str) -> str:
    """Blank inline code spans (same length) so examples inside backticks are not links."""
    return INLINE_CODE_RE.sub(lambda m: " " * len(m.group(0)), line)


def extract_markdown(rel_path: str, text: str) -> Dict[str, List[Dict[str, Any]]]:
    """Return heading symbols, relative link edges and portability findings for one Markdown file."""
    symbols: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    findings: List[Dict[str, Any]] = []
    src_dir = posixpath.dirname(rel_path)
    for lineno, line in _strip_fenced_code(text.splitlines()):
        heading = MD_HEADING_RE.match(line)
        if heading:
            title = heading.group(2).strip()
            symbols.append({
                "name": title[:200], "qualname": f"{rel_path}#{title[:200]}", "kind": f"md_h{len(heading.group(1))}",
                "lineno": lineno, "end_lineno": lineno, "doc": "",
            })
        prose = strip_inline_code(line)
        for match in MD_LINK_RE.finditer(prose):
            target = match.group(2).strip("<>")
            if EXTERNAL_SCHEME_RE.match(target):
                kind = "md_external"
                resolved = target
            elif target.startswith("#"):
                kind = "md_anchor"
                resolved = f"{rel_path}{target}"
            else:
                kind = "md_link"
                path_part = urllib.parse.unquote(target.split("#", 1)[0].split("?", 1)[0])
                if path_part.startswith("/"):
                    resolved = posixpath.normpath(path_part.lstrip("/")) or "."
                elif path_part:
                    resolved = posixpath.normpath(posixpath.join(src_dir, path_part))
                else:
                    resolved = rel_path
            edges.append({"src_symbol": rel_path, "kind": kind, "target": resolved, "lineno": lineno})
        for match in WIKILINK_RE.finditer(prose):
            findings.append({"lineno": lineno, "code": "WIKILINK_CONSTRUCT", "excerpt": match.group(0)[:120]})
        if VAULT_URI_RE.search(prose):
            findings.append({"lineno": lineno, "code": "VAULT_URI_SCHEME", "excerpt": line.strip()[:120]})
    return {"symbols": symbols, "edges": edges, "findings": findings}


# ---------------------------------------------------------------------------
# Build / query
# ---------------------------------------------------------------------------

def _iter_sources(root: Path, include: Sequence[str], exclude_dirs: Iterable[str]) -> List[Path]:
    excluded = set(exclude_dirs)
    found: List[Path] = []
    for path in sorted(root.rglob("*")):
        rel_parts = path.relative_to(root).parts
        if any(part in excluded for part in rel_parts[:-1]) or (path.is_dir() and path.name in excluded):
            continue
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(path.name, pat) for pat in include):
            found.append(path)
    return found


def _delete_path(conn: sqlite3.Connection, rel: str, has_fts: bool) -> None:
    if has_fts:
        ids = [r[0] for r in conn.execute("SELECT id FROM symbols WHERE path=?", (rel,))]
        conn.executemany("DELETE FROM symbol_fts WHERE rowid=?", [(i,) for i in ids])
    conn.execute("DELETE FROM symbols WHERE path=?", (rel,))
    conn.execute("DELETE FROM edges WHERE src_path=?", (rel,))
    conn.execute("DELETE FROM portability WHERE path=?", (rel,))
    conn.execute("DELETE FROM files WHERE path=?", (rel,))


def build_graph(
    repo_root: Path | str,
    db_path: Path | str,
    *,
    include: Sequence[str] = ("*.py", "*.md"),
    exclude_dirs: Iterable[str] = (".git", "__pycache__", ".venv", "node_modules", ".pytest_cache"),
    max_file_bytes: int = 2_000_000,
) -> Dict[str, Any]:
    """Incrementally index ``repo_root`` into ``db_path``; unchanged files are skipped by SHA-256."""
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise CodeGraphError("ROOT_NOT_DIRECTORY", root.as_posix())
    conn = open_graph(db_path)
    has_fts = _has_fts(conn)
    stats = {"indexed": 0, "unchanged": 0, "removed": 0, "skipped_large": 0, "errors": []}
    try:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('repo_root', ?)", (root.as_posix(),))
        known = {r["path"]: r["sha256"] for r in conn.execute("SELECT path, sha256 FROM files")}
        seen: set[str] = set()
        for path in _iter_sources(root, include, exclude_dirs):
            rel = path.relative_to(root).as_posix()
            raw = path.read_bytes()
            if len(raw) > max_file_bytes:
                stats["skipped_large"] += 1
                continue
            seen.add(rel)
            sha = hashlib.sha256(raw).hexdigest()
            if known.get(rel) == sha:
                stats["unchanged"] += 1
                continue
            _delete_path(conn, rel, has_fts)
            text = raw.decode("utf-8", errors="replace")
            if rel.endswith(".py"):
                kind = "python"
                extracted = extract_python(rel, text)
                findings: List[Dict[str, Any]] = []
                for err in extracted.get("errors", []):
                    stats["errors"].append({"path": rel, **err})
            else:
                kind = "markdown"
                extracted = extract_markdown(rel, text)
                findings = extracted["findings"]
            conn.execute("INSERT INTO files(path, sha256, kind, bytes) VALUES(?,?,?,?)", (rel, sha, kind, len(raw)))
            for sym in extracted["symbols"]:
                cur = conn.execute(
                    "INSERT INTO symbols(path, name, qualname, kind, lineno, end_lineno, doc) VALUES(?,?,?,?,?,?,?)",
                    (rel, sym["name"], sym["qualname"], sym["kind"], sym["lineno"], sym["end_lineno"], sym["doc"]),
                )
                if has_fts:
                    conn.execute(
                        "INSERT INTO symbol_fts(rowid, name, qualname, path, doc) VALUES(?,?,?,?,?)",
                        (cur.lastrowid, sym["name"], sym["qualname"], rel, sym["doc"]),
                    )
            conn.executemany(
                "INSERT INTO edges(src_path, src_symbol, kind, target, lineno) VALUES(?,?,?,?,?)",
                [(rel, e["src_symbol"], e["kind"], e["target"], e["lineno"]) for e in extracted["edges"]],
            )
            conn.executemany(
                "INSERT INTO portability(path, lineno, code, excerpt) VALUES(?,?,?,?)",
                [(rel, f["lineno"], f["code"], f["excerpt"]) for f in findings],
            )
            stats["indexed"] += 1
        for rel in sorted(set(known) - seen):
            _delete_path(conn, rel, has_fts)
            stats["removed"] += 1
        conn.commit()
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("files", "symbols", "edges", "portability")
        }
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()
    return {"ok": True, "db": str(db_path), "journal_mode": journal, "fts5": has_fts, **stats, "counts": counts}


def _fts_query(text: str) -> str:
    tokens = [t for t in re.findall(r"[A-Za-z0-9_]+", text) if t]
    return " ".join(f'"{t}"*' for t in tokens)


def search(db_path: Path | str, query: str, *, limit: int = 20) -> Dict[str, Any]:
    """Rank symbols by FTS5 BM25 (or a LIKE fallback) for a free-text query."""
    if not query.strip():
        raise CodeGraphError("QUERY_EMPTY")
    conn = open_existing_graph(db_path)
    try:
        if _has_fts(conn) and _fts_query(query):
            rows = conn.execute(
                "SELECT s.path, s.qualname, s.kind, s.lineno FROM symbol_fts f JOIN symbols s ON s.id = f.rowid "
                "WHERE symbol_fts MATCH ? ORDER BY bm25(symbol_fts), s.path, s.lineno LIMIT ?",
                (_fts_query(query), int(limit)),
            ).fetchall()
            engine = "fts5"
        else:
            like = f"%{query.strip()}%"
            rows = conn.execute(
                "SELECT path, qualname, kind, lineno FROM symbols WHERE qualname LIKE ? OR doc LIKE ? "
                "ORDER BY path, lineno LIMIT ?",
                (like, like, int(limit)),
            ).fetchall()
            engine = "like"
    finally:
        conn.close()
    return {"engine": engine, "query": query, "hits": [dict(r) for r in rows]}


def link_target_state(root: Path, target: str) -> str:
    """``exists`` | ``missing`` | ``outside_root`` for one repo-relative link target."""
    if target.startswith("/") or target == ".." or target.startswith("../"):
        return "outside_root"
    candidate = (root / target).resolve()
    if candidate != root and root not in candidate.parents:
        return "outside_root"
    return "exists" if candidate.exists() else "missing"


def link_report(db_path: Path | str, repo_root: Path | str | None = None) -> Dict[str, Any]:
    """Broken relative Markdown links and non-portable wiki constructs.

    Edges come from the index; whether a target exists is read from the filesystem under
    ``repo_root`` (default: the root recorded by the last ``build``), so the index ``include``
    filter never decides link validity.
    """
    conn = open_existing_graph(db_path)
    try:
        if repo_root is None:
            row = conn.execute("SELECT value FROM meta WHERE key='repo_root'").fetchone()
            if not row:
                raise CodeGraphError("GRAPH_ROOT_UNKNOWN", "rebuild the graph or pass repo_root")
            repo_root = row[0]
        root = Path(repo_root).resolve()
        if not root.is_dir():
            raise CodeGraphError("ROOT_NOT_DIRECTORY", root.name)
        broken = []
        checked = 0
        for row in conn.execute("SELECT src_path, target, lineno FROM edges WHERE kind='md_link' ORDER BY src_path, lineno"):
            checked += 1
            state = link_target_state(root, row["target"])
            if state != "exists":
                broken.append({**dict(row), "state": state})
        portability = [dict(r) for r in conn.execute("SELECT path, lineno, code, excerpt FROM portability ORDER BY path, lineno")]
    finally:
        conn.close()
    return {"broken_links": broken, "links_checked": checked, "link_resolution": "filesystem",
            "portability_findings": portability, "plain_markdown_ok": not portability}


def neighbors(db_path: Path | str, rel_path: str) -> Dict[str, Any]:
    conn = open_existing_graph(db_path)
    try:
        outbound = [dict(r) for r in conn.execute(
            "SELECT kind, target, lineno FROM edges WHERE src_path=? ORDER BY lineno", (rel_path,))]
        inbound = [dict(r) for r in conn.execute(
            "SELECT src_path, kind, lineno FROM edges WHERE target=? ORDER BY src_path, lineno", (rel_path,))]
    finally:
        conn.close()
    return {"path": rel_path, "outbound": outbound, "inbound": inbound}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos code-graph", description=__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    parser.add_argument("command", choices=("build", "search", "links", "neighbors"))
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json")
        cfg = resolve_locked_config(args.config_json, args.input_json, args.manual_set, expected_kind=CONFIG_KIND,
                                    allow_new_top_keys=("query", "path"))
        settings: Mapping[str, Any] = cfg["graph"]
        root = Path(settings["repo_root"])
        db = Path(settings["db_path"])
        if not db.is_absolute():
            db = root / db
        if args.command == "build":
            result = build_graph(root, db, include=settings["include"], exclude_dirs=settings["exclude_dirs"],
                                 max_file_bytes=int(settings["max_file_bytes"]))
        elif args.command == "search":
            result = search(db, str(cfg.get("query", "")), limit=int(settings["search_limit"]))
        elif args.command == "links":
            result = link_report(db, root)
        else:
            result = neighbors(db, str(cfg.get("path", "")))
        result["config_sha256"] = cfg["_config_provenance"]["effective_sha256"]
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (ConfigRefusal, CodeGraphError) as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
