# SPDX-License-Identifier: Apache-2.0
"""All-aspect-agnostic 5-runtime continuity, CLI anti-reinvention guard, and incremental pattern/map extractor.

Pure-stdlib core with optional PyTorch acceleration when installed (`dependencies = []` preserved).
Follows Patchwork-OS 3-layer locked config precedence: `config-json < input-json < --set`.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import re
import sqlite3
import sys
from typing import Any, Mapping, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS extracted_items (
    item_key TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    source_name TEXT NOT NULL,
    item_id TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    observed_utc TEXT NOT NULL,
    target_score REAL NOT NULL,
    features_json TEXT NOT NULL,
    first_seen_utc TEXT NOT NULL,
    last_checked_utc TEXT NOT NULL
);
"""

PATH_ARG_KEYS = ("Path", "TargetFile", "file_path", "target_file", "path")
CONTENT_ARG_KEYS = ("Content", "CodeContent", "Replacement", "content", "new_str", "new_string", "text")
SCRATCH_PY_RE = re.compile(r"(?:^|/)\.scratch/.+\.py$", re.IGNORECASE)


class PatternExtractRefusal(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_config(
    config_json: str | Path | Mapping[str, Any] | None,
    input_json: str | Path | Mapping[str, Any] | None = None,
    set_pairs: Sequence[str] | None = None,
) -> dict[str, Any]:
    if config_json is None:
        raise PatternExtractRefusal("CONFIG_REQUIRED", "--config-json is mandatory")
    return resolve_locked_config(
        config_json,
        input_json,
        set_pairs,
        expected_kind="pwos-pattern-extract-config",
        allow_new_top_keys=("session_state", "tool_event", "samples", "map_nodes", "prompt_text", "repo_root"),
    )


def evaluate_continuity(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Build deterministic 5-runtime compact-epoch continuity payload with budget elevation."""
    contract = cfg["continuity_contract"]
    state = cfg.get("session_state") or {}
    runtime = str(state.get("runtime") or "unknown").strip().lower()
    if runtime not in set(cfg.get("runtimes") or ()) and runtime != "unknown":
        raise PatternExtractRefusal("CONTINUITY_RUNTIME_UNSUPPORTED", runtime)
    epoch = int(state.get("compact_epoch", 0))
    if epoch < 0:
        raise PatternExtractRefusal("CONTINUITY_EPOCH_INVALID", str(epoch))
    budget = int(
        contract["compact_epoch_budget_chars"] if epoch > 0 else contract["default_budget_chars"]
    )
    catalog_ids = [str(e["id"]) for e in (cfg.get("canonical_cli_catalog") or ()) if isinstance(e, Mapping) and e.get("id")]
    commits = [str(c).strip() for c in (state.get("recent_commits") or ()) if str(c).strip()][: int(contract.get("recent_commits_limit", 5))]
    parts: list[str] = [f"compact_epoch={epoch}"]
    for key in ("active_plan", "last_completed", "next_action"):
        val = " ".join(str(state.get(key) or "").split())
        if val:
            parts.append(f"{key}={val}")
    if commits:
        parts.append("recent_commits=" + " | ".join(commits))
    if catalog_ids:
        parts.append("canonical_clis=" + ",".join(catalog_ids))
    summary = "; ".join(parts)[:budget]
    return {
        "ok": True,
        "runtime": runtime,
        "compact_epoch": epoch,
        "budget_chars": budget,
        "elevated_budget": epoch > 0,
        "summary": summary,
        "summary_chars": len(summary),
        "canonical_cli_count": len(catalog_ids),
    }


def evaluate_cli_guard(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Detect ad-hoc scratch script reinvention across all 5 runtime tool-arg casings."""
    event = cfg.get("tool_event") or {}
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), Mapping) else event
    raw_path = ""
    for key in PATH_ARG_KEYS:
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            raw_path = val.strip().replace("\\", "/")
            break
    content = ""
    for key in CONTENT_ARG_KEYS:
        val = tool_input.get(key)
        if isinstance(val, str) and val:
            content = val
            break
    if cfg.get("scratch_only_guard", True) and not SCRATCH_PY_RE.search(raw_path):
        return {"decision": "allow", "path": raw_path, "matched_cli": None}

    low = content.lower()
    for entry in cfg.get("canonical_cli_catalog") or ():
        if not isinstance(entry, Mapping):
            continue
        toks = [str(t).lower() for t in (entry.get("reinvention_tokens") or ()) if str(t).strip()]
        co_toks = [str(t).lower() for t in (entry.get("required_co_tokens") or ()) if str(t).strip()]
        if any(t in low for t in toks) and (not co_toks or any(c in low for c in co_toks)):
            return {
                "decision": "deny",
                "code": "CANONICAL_CLI_REINVENTION_REFUSED",
                "path": raw_path,
                "matched_cli": str(entry.get("id", "")),
                "canonical_entrypoint": str(entry.get("entrypoint", "")),
            }
    return {"decision": "allow", "path": raw_path, "matched_cli": None}


def _unit_vec(vec: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm if norm > 1e-8 else 0.0 for v in vec]


def _fit_frozen_kmeans_stdlib(rows: list[list[float]], k: int, seed: int, iters: int = 20) -> list[list[float]]:
    """Deterministic L2-normalized K-means fitted strictly on training vectors (pure stdlib)."""
    unit = [_unit_vec(r) for r in rows]
    n = len(unit)
    d = len(unit[0])
    eff_k = max(1, min(int(k), n))
    rng = random.Random(int(seed))
    chosen = rng.sample(range(n), eff_k)
    centroids = [list(unit[i]) for i in chosen]
    for _ in range(iters):
        buckets: list[list[list[float]]] = [[] for _ in range(eff_k)]
        for u in unit:
            best = max(range(eff_k), key=lambda ci: sum(a * b for a, b in zip(u, centroids[ci])))
            buckets[best].append(u)
        changed = False
        for ci in range(eff_k):
            if not buckets[ci]:
                continue
            mean_v = [sum(v[j] for v in buckets[ci]) / len(buckets[ci]) for j in range(d)]
            new_c = _unit_vec(mean_v)
            if any(abs(a - b) > 1e-5 for a, b in zip(new_c, centroids[ci])):
                changed = True
                centroids[ci] = new_c
        if not changed:
            break
    return centroids


def _assign_frozen_clusters_stdlib(rows: list[list[float]], centroids: list[list[float]]) -> list[int]:
    out: list[int] = []
    for r in rows:
        u = _unit_vec(r)
        best = max(range(len(centroids)), key=lambda ci: sum(a * b for a, b in zip(u, centroids[ci])))
        out.append(best)
    return out


def _feature_attention_weights(X_tr: list[list[float]], y_tr: list[float]) -> list[float]:
    """Compute softmax-normalized absolute feature-target correlation weights strictly on train rows."""
    n = len(X_tr)
    d = len(X_tr[0])
    my = sum(y_tr) / n
    sy = math.sqrt(sum((v - my) ** 2 for v in y_tr)) or 1.0
    scores: list[float] = []
    for j in range(d):
        col = [row[j] for row in X_tr]
        mx = sum(col) / n
        sx = math.sqrt(sum((v - mx) ** 2 for v in col)) or 1.0
        cov = sum((a - mx) * (b - my) for a, b in zip(col, y_tr))
        corr = abs(cov / (sx * sy))
        scores.append(corr)
    mx_s = max(scores) if scores else 0.0
    exps = [math.exp((s - mx_s) * 2.0) for s in scores]
    tot = sum(exps) or 1.0
    return [round(e / tot, 5) for e in exps]


def extract_patterns(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """DB-incremental SQLite ingestion + chronological train-only frozen 4-archetype extraction."""
    ext_cfg = cfg["extractor"]
    db_path = Path(str(ext_cfg["db_path"]))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA_SQL)

    sig_specs = cfg["signal_patterns"]
    compiled = {k: [re.compile(p, re.I) for p in pats] for k, pats in sig_specs.items()}
    sig_names = list(sig_specs.keys())
    map_feat_names = list(cfg["map_feature_names"])

    samples = list(cfg.get("samples") or ())
    map_nodes = list(cfg.get("map_nodes") or ())
    domain = "multi_map" if map_nodes else "runtime_logs"
    feature_names = map_feat_names if domain == "multi_map" else sig_names

    now_utc = _utc_now()
    inserted_new = 0
    updated = 0
    skipped_unchanged = 0

    try:
        if domain == "multi_map":
            for node in map_nodes:
                mname = str(node["map_name"]).strip()
                nid = str(node["node_id"]).strip()
                obs = str(node.get("observed_utc") or now_utc)
                feats = {k: round(float(node.get("features", {}).get(k, 0.0)), 5) for k in map_feat_names}
                score = float(node.get("priority_score", 0.5))
                ikey = f"{domain}::{mname}::{nid}"
                csha = _sha256_bytes(json.dumps({"f": feats, "s": score}, sort_keys=True).encode("utf-8"))
                ex = con.execute("SELECT content_sha256, first_seen_utc FROM extracted_items WHERE item_key = ?", (ikey,)).fetchone()
                if ex is not None and ex["content_sha256"] == csha:
                    con.execute("UPDATE extracted_items SET last_checked_utc = ? WHERE item_key = ?", (now_utc, ikey))
                    skipped_unchanged += 1
                    continue
                first_seen = ex["first_seen_utc"] if ex is not None else now_utc
                con.execute(
                    "INSERT OR REPLACE INTO extracted_items (item_key, domain, source_name, item_id, content_sha256, observed_utc, target_score, features_json, first_seen_utc, last_checked_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (ikey, domain, mname, nid, csha, obs, score, json.dumps(feats, sort_keys=True), first_seen, now_utc),
                )
                if ex is None:
                    inserted_new += 1
                else:
                    updated += 1
        else:
            for s in samples:
                rt = str(s["runtime"]).strip()
                sid = str(s["session_id"]).strip()
                text = str(s.get("text") or "")
                obs = str(s.get("observed_utc") or now_utc)
                csha = _sha256_bytes(text.encode("utf-8"))
                ikey = f"{domain}::{rt}::{sid}"
                ex = con.execute("SELECT content_sha256, first_seen_utc FROM extracted_items WHERE item_key = ?", (ikey,)).fetchone()
                if ex is not None and ex["content_sha256"] == csha:
                    con.execute("UPDATE extracted_items SET last_checked_utc = ? WHERE item_key = ?", (now_utc, ikey))
                    skipped_unchanged += 1
                    continue
                scale = max(1.0, math.log1p(max(1, len(text.splitlines()))))
                feats = {fname: round(min(5.0, math.log1p(sum(len(p.findall(text)) for p in pats)) / scale), 5) for fname, pats in compiled.items()}
                neg_keys = [k for k in sig_names if k != "recovery_pass"]
                sev = max(0.0, min(1.0, (sum(feats[k] for k in neg_keys) / max(1.0, len(neg_keys) * 0.45)) - 0.15 * feats.get("recovery_pass", 0.0)))
                first_seen = ex["first_seen_utc"] if ex is not None else now_utc
                con.execute(
                    "INSERT OR REPLACE INTO extracted_items (item_key, domain, source_name, item_id, content_sha256, observed_utc, target_score, features_json, first_seen_utc, last_checked_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (ikey, domain, rt, sid, csha, obs, round(sev, 5), json.dumps(feats, sort_keys=True), first_seen, now_utc),
                )
                if ex is None:
                    inserted_new += 1
                else:
                    updated += 1
        con.commit()

        rows = con.execute(
            "SELECT * FROM extracted_items WHERE domain = ? ORDER BY observed_utc ASC, item_key ASC",
            (domain,),
        ).fetchall()
        min_rows = int(ext_cfg.get("min_train_rows", 6))
        if len(rows) < min_rows:
            raise PatternExtractRefusal("PATTERN_INSUFFICIENT_ROWS", f"{len(rows)} < {min_rows}")

        X = [[float(json.loads(r["features_json"]).get(k, 0.0)) for k in feature_names] for r in rows]
        y = [float(r["target_score"]) for r in rows]
        split = max(2, min(len(X) - 1, int(len(X) * (1.0 - float(ext_cfg.get("val_fraction", 0.2))))))
        X_tr, y_tr = X[:split], y[:split]

        d = len(feature_names)
        mu = [sum(row[j] for row in X_tr) / len(X_tr) for j in range(d)]
        sd = [math.sqrt(sum((row[j] - mu[j]) ** 2 for row in X_tr) / len(X_tr)) or 1.0 for j in range(d)]
        X_tr_n = [[(row[j] - mu[j]) / sd[j] for j in range(d)] for row in X_tr]
        X_all_n = [[(row[j] - mu[j]) / sd[j] for j in range(d)] for row in X]

        attn_weights = _feature_attention_weights(X_tr_n, y_tr)
        centroids = _fit_frozen_kmeans_stdlib(X_tr_n, int(ext_cfg.get("n_archetypes", 4)), int(ext_cfg.get("seed", 20261222)))
        labels = _assign_frozen_clusters_stdlib(X_all_n, centroids)

        archetypes: list[dict[str, Any]] = []
        for ci in range(len(centroids)):
            idxs = [i for i, c in enumerate(labels) if c == ci]
            if not idxs:
                continue
            src_dist: dict[str, int] = defaultdict(int)
            for i in idxs:
                src_dist[str(rows[i]["source_name"])] += 1
            mean_score = sum(y[i] for i in idxs) / len(idxs)
            col_means = [sum(X[i][j] for i in idxs) / len(idxs) for j in range(d)]
            dom_f = feature_names[max(range(d), key=lambda j: col_means[j])]
            archetypes.append({
                "archetype_id": f"A{ci + 1}",
                "member_count": len(idxs),
                "mean_score": round(mean_score, 4),
                "dominant_feature": dom_f,
                "source_distribution": dict(src_dist),
            })
        archetypes.sort(key=lambda a: -a["mean_score"])

        bridges: list[dict[str, Any]] = []
        if domain == "multi_map":
            by_id: dict[str, set[str]] = defaultdict(set)
            for r in rows:
                by_id[str(r["item_id"])].add(str(r["source_name"]))
            bridges = [{"node_id": nid, "maps": sorted(ms)} for nid, ms in sorted(by_id.items()) if len(ms) >= 2]

        return {
            "ok": True,
            "domain": domain,
            "backend": "pure_stdlib_frozen_kmeans",
            "ingest_delta": {"inserted_new": inserted_new, "updated": updated, "skipped_unchanged": skipped_unchanged},
            "total_items": len(rows),
            "train_rows": split,
            "val_rows": len(rows) - split,
            "train_cutoff_utc": str(rows[split - 1]["observed_utc"]),
            "val_start_utc": str(rows[split]["observed_utc"]),
            "top_attention_features": sorted(zip(feature_names, attn_weights), key=lambda kv: -kv[1]),
            "archetypes": archetypes,
            "cross_map_bridges": bridges,
        }
    finally:
        con.close()


SLASH_SKILL_TOKEN_RE = re.compile(r"(?:^|[\s(\[{,:;])([/$])([a-z][a-z0-9_-]{1,63})", re.IGNORECASE)


def resolve_skill_aliases(cfg: Mapping[str, Any], prompt_text: str | None = None) -> dict[str, Any]:
    """Resolve leading, mid-prompt, and aliased /skill or $skill tokens from config without hardcoding."""
    raw = str(prompt_text if prompt_text is not None else (cfg.get("prompt_text") or ""))
    alias_map = {
        str(k).strip().lower(): str(v).strip().lower()
        for k, v in (cfg.get("skill_aliases") or {}).items()
        if str(k).strip() and str(v).strip()
    }
    resolutions: list[dict[str, Any]] = []
    canonical_seen: list[str] = []
    leading_broken = False
    cursor = 0
    for m in SLASH_SKILL_TOKEN_RE.finditer(raw):
        prefix = raw[cursor : m.start(1)].strip()
        if prefix:
            leading_broken = True
        sigil = m.group(1)
        token = m.group(2).lower()
        canonical = alias_map.get(token, token)
        is_alias = canonical != token
        if is_alias or leading_broken:
            resolutions.append({
                "sigil": sigil,
                "raw_token": token,
                "canonical_skill": canonical,
                "aliased": is_alias,
                "mid_prompt": leading_broken,
            })
        if canonical not in canonical_seen:
            canonical_seen.append(canonical)
        cursor = m.end(2)
    return {
        "ok": True,
        "canonical_skills": canonical_seen,
        "alias_resolutions": resolutions,
        "mid_prompt_recovered": sum(1 for r in resolutions if r["mid_prompt"]),
        "aliased_count": sum(1 for r in resolutions if r["aliased"]),
    }


def collect_repo_maps(cfg: Mapping[str, Any], repo_root: str | Path | None = None) -> list[dict[str, Any]]:
    """Collect multi-map feature nodes across repository artifacts using config-driven glob specs."""
    root = Path(str(repo_root if repo_root is not None else (cfg.get("repo_root") or "."))).resolve()
    specs = list(cfg.get("repo_map_sources") or ())
    if not specs:
        raise PatternExtractRefusal("REPO_MAP_SOURCES_EMPTY", "repo_map_sources must be non-empty")
    nodes: list[dict[str, Any]] = []
    now_ts = datetime.now(timezone.utc).timestamp()
    for spec in specs:
        mname = str(spec["map_name"]).strip()
        pattern = str(spec["glob"]).strip()
        max_files = max(1, int(spec.get("max_files", 64)))
        matched = sorted(p for p in root.glob(pattern) if p.is_file())[:max_files]
        for fpath in matched:
            rel = fpath.relative_to(root).as_posix()
            st = fpath.stat()
            txt = fpath.read_text(encoding="utf-8", errors="ignore")
            lines = txt.splitlines()
            imports_or_links = sum(
                1 for ln in lines if ("import " in ln or "from " in ln or "](" in ln or "config/" in ln)
            )
            todo_or_risk = sum(
                1 for ln in lines if any(tok in ln.lower() for tok in ("todo", "fixme", "hack", "deprecated"))
            )
            age_days = max(0.0, (now_ts - st.st_mtime) / 86400.0)
            out_log = round(math.log1p(imports_or_links), 5)
            in_log = round(math.log1p(max(1, len(lines) // 25)), 5)
            risk = round(min(1.0, todo_or_risk * 0.2), 5)
            orphan = 1.0 if imports_or_links == 0 else 0.0
            stale = round(min(1.0, age_days / 30.0), 5)
            health = round(max(0.0, min(1.0, 1.0 - 0.4 * risk - 0.3 * orphan - 0.2 * stale)), 5)
            priority = round(max(0.05, min(0.99, 0.35 * risk + 0.25 * orphan + 0.25 * (1.0 - health) + 0.15 * stale)), 5)
            obs = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            nodes.append({
                "map_name": mname,
                "node_id": fpath.stem,
                "rel_path": rel,
                "observed_utc": obs,
                "priority_score": priority,
                "features": {
                    "in_degree_log": in_log,
                    "out_degree_log": out_log,
                    "centrality_ratio": round(out_log / max(0.5, in_log + out_log), 5),
                    "ambiguity_or_risk": risk,
                    "orphan_flag": orphan,
                    "staleness_norm": stale,
                    "cross_map_links": round(min(1.0, imports_or_links / 10.0), 5),
                    "health_signal": health,
                },
            })
    return nodes


def synthesize_upgrades(extract_result: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Synthesize 4-disposition (eliminate/automate/delegate/defer) + synergy/limit-coverage candidates."""
    dispositions = [str(d) for d in (cfg.get("upgrade_dispositions") or ("eliminate", "automate", "delegate", "defer"))]
    archetypes = list(extract_result.get("archetypes") or ())
    bridges = list(extract_result.get("cross_map_bridges") or ())
    candidates: list[dict[str, Any]] = []
    for idx, arch in enumerate(archetypes):
        dom = str(arch.get("dominant_feature", ""))
        score = float(arch.get("mean_score", 0.0))
        if dom in ("orphan_flag", "staleness_norm") and "eliminate" in dispositions:
            disp = "eliminate"
            synergy = "Prune or merge stale/orphan nodes before adding new controls."
            limit_cov = "Verify incoming references across cross-map bridges before deletion."
        elif dom in ("ambiguity_or_risk", "out_degree_log") and "automate" in dispositions:
            disp = "automate"
            synergy = "Promote recurring ambiguity/risk hotspots into deterministic config-driven gates."
            limit_cov = "Bound gate execution budget and preserve fail-closed locked keys."
        elif score >= 0.45 and "delegate" in dispositions:
            disp = "delegate"
            synergy = "Route multi-map structural refactors to isolated cross-family verification seats."
            limit_cov = "Enforce composer != validator independence with immutable receipts."
        else:
            disp = dispositions[-1]
            synergy = "Retain healthy low-risk surfaces in incremental feedforward monitoring."
            limit_cov = "Re-evaluate only upon observed drift or regression delta."
        candidates.append({
            "rank": idx + 1,
            "archetype_id": arch.get("archetype_id"),
            "disposition": disp,
            "dominant_feature": dom,
            "mean_score": score,
            "member_count": arch.get("member_count", 0),
            "synergistic_assimilation": synergy,
            "counterpart_limit_coverage": limit_cov,
        })
    return {
        "ok": True,
        "domain": extract_result.get("domain"),
        "cross_map_bridge_count": len(bridges),
        "dispositions_supported": dispositions,
        "candidates": candidates,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pwos pattern-extract",
        description="5-runtime continuity, CLI anti-reinvention guard, alias resolver, and incremental pattern/map extractor.",
    )
    add_three_layer_cli_arguments(parser)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("contract", "check-continuity", "check-cli-guard", "extract", "extract-repo-maps", "resolve-aliases", "synthesize-upgrades"):
        sub.add_parser(name)
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config_json, args.input_json, args.manual_set)
        if args.cmd == "contract":
            out: dict[str, Any] = {
                "ok": True,
                "kind": cfg["kind"],
                "authority": cfg["authority"],
                "runtimes": list(cfg["runtimes"]),
                "canonical_cli_count": len(cfg.get("canonical_cli_catalog") or ()),
                "map_feature_count": len(cfg.get("map_feature_names") or ()),
                "repo_map_source_count": len(cfg.get("repo_map_sources") or ()),
                "skill_alias_count": len(cfg.get("skill_aliases") or {}),
                "n_archetypes": int(cfg["extractor"]["n_archetypes"]),
            }
        elif args.cmd == "check-continuity":
            out = evaluate_continuity(cfg)
        elif args.cmd == "check-cli-guard":
            out = evaluate_cli_guard(cfg)
        elif args.cmd == "resolve-aliases":
            out = resolve_skill_aliases(cfg)
        elif args.cmd == "extract-repo-maps":
            merged = dict(cfg)
            merged["map_nodes"] = collect_repo_maps(cfg)
            out = extract_patterns(merged)
        elif args.cmd == "synthesize-upgrades":
            merged = dict(cfg)
            if not merged.get("map_nodes") and not merged.get("samples"):
                merged["map_nodes"] = collect_repo_maps(cfg)
            ext = extract_patterns(merged)
            out = synthesize_upgrades(ext, cfg)
        else:
            out = extract_patterns(cfg)
    except (ConfigRefusal, PatternExtractRefusal) as exc:
        code = getattr(exc, "code", "PATTERN_EXTRACT_REFUSED")
        print(json.dumps({"ok": False, "code": code, "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if out.get("decision") == "deny" else 0


if __name__ == "__main__":
    raise SystemExit(main())
