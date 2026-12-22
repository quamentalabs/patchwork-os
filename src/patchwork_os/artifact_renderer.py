#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Standalone canonical visual brief renderer and static allowlist linter for Patchwork-OS.

Config precedence:
  config.json < input.json < explicit --set dotted.key=value overrides

Security and clean-room invariants:
  - Enforces strict visual-only schema keys and HTML/SVG tag allowlist (`silent_visual_only: true`).
  - Zero external CDN/network URLs in rendered HTML (`allow_external_network: false`).
  - Security-locked config keys refuse override via input.json or --set.
  - All user prose is HTML-escaped; interactive ROI SVG uses text nodes and stroke floor >= #4A4A4A.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "templates" / "canonical-visual-brief" / "config.json"
SCHEMA_VERSION = 3
CONFIG_KIND = "pwos-visual-brief-config"
INPUT_KIND = "pwos-visual-brief-input"
TEMPLATE_ID = "pwos-visual-brief"

DEFAULT_LOCKED = frozenset({
    "schema_version",
    "kind",
    "security_locked_keys",
    "silent_visual_only",
    "allow_external_network",
})
HUES = frozenset({"primary", "me", "be", "fe", "ai"})
AUDIENCES = frozenset({"shareable", "internal"})
EVIDENCE_KINDS = frozenset({"confirmed", "hypothesis", "unknown"})
ROUTE_KINDS = frozenset({"primary", "branch", "backup"})
LAYOUT_BOUNDS = {
    "max_width": (640, 2400),
    "hero_radius": (0, 64),
    "card_radius": (0, 64),
    "mobile_breakpoint": (480, 1280),
}
REQUIRED_TOKENS = (
    "primary", "bg", "card", "card2", "ink", "bright", "muted",
    "line", "svg_floor", "crit", "warn", "ok", "me", "be", "fe", "ai",
)

# Strict allowlists enforce default-deny on unknown input keys and non-visual HTML elements
ALLOWED_CONFIG_TOP_KEYS = frozenset({
    "schema_version", "kind", "template", "security_locked_keys",
    "silent_visual_only", "allow_external_network", "page", "layout", "tokens",
})
ALLOWED_INPUT_TOP_KEYS = frozenset({"schema_version", "kind", "page", "hero", "tabs"})
ALLOWED_PAGE_KEYS = frozenset({"title", "lang", "audience", "favicon"})
ALLOWED_HERO_KEYS = frozenset({"capsule", "h1", "p", "tags"})
ALLOWED_TAB_KEYS = frozenset({
    "id", "label", "hue", "recovery", "status_banner",
    "telemetry", "timeline", "spine_flow", "routes", "decision_widget", "cards",
})
ALLOWED_CARD_KEYS = frozenset({
    "id", "eyebrow", "title", "body", "hue", "formula",
    "ko", "en", "callout", "do_items", "dont_items", "table", "details",
})
ALLOWED_HTML_TAGS = frozenset({
    "html", "head", "meta", "title", "style", "body", "main", "header", "nav",
    "section", "article", "aside", "footer", "div", "span", "h1", "h2", "h3",
    "p", "ul", "ol", "li", "strong", "b", "small", "table", "thead", "tbody",
    "tr", "th", "td", "details", "summary", "button", "figure", "figcaption",
    "script", "svg", "circle", "polygon", "line", "rect", "text",
})

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,95}$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
LANG_RE = re.compile(r"^[a-zA-Z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
LINT_EXTERNAL_ASSET_RE = re.compile(
    r"""(?:src|href)\s*=\s*["']https?://|@import\s+url\(["']?https?://""",
    re.IGNORECASE,
)


class ArtifactError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _require(ok: bool, code: str, detail: str = "") -> None:
    if not ok:
        raise ArtifactError(code, detail)


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        _require(k not in out, "DUPLICATE_JSON_KEY", k)
        out[k] = v
    return out


def _read_json(path: Path) -> dict[str, Any]:
    _require(path.is_file(), "FILE_ABSENT", str(path))
    obj = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_pairs)
    _require(isinstance(obj, dict), "JSON_OBJECT_REQUIRED", str(path))
    return obj


def _check_allowed_keys(obj: Mapping[str, Any], allowed: frozenset[str], scope: str) -> None:
    unknown = sorted(set(obj.keys()) - allowed)
    _require(not unknown, "UNKNOWN_SCHEMA_KEY", f"{scope}: {unknown}")


def _text(value: Any, name: str) -> str:
    _require(isinstance(value, str) and bool(value.strip()) and "\x00" not in value, "TEXT_REQUIRED", name)
    value.encode("utf-8")
    return value


def _check_id(value: Any, seen: set[str], kind: str) -> str:
    s = _text(value, kind)
    _require(bool(ID_RE.fullmatch(s)) and "--" not in s, "ID_INVALID", f"{kind}={s}")
    _require(s not in seen, "ID_DUPLICATE", f"{kind}={s}")
    seen.add(s)
    return s


def _parse_scalar(raw: str) -> Any:
    s = raw.strip()
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
        try:
            return json.loads(s)
        except ValueError:
            pass
    return raw


def _apply_overrides(target: dict[str, Any], overrides: Sequence[str], locked: frozenset[str]) -> dict[str, Any]:
    out = copy.deepcopy(target)
    for item in overrides:
        _require("=" in item, "OVERRIDE_SYNTAX_INVALID", item)
        key_path, raw_val = item.split("=", 1)
        parts = [p.strip() for p in key_path.split(".") if p.strip()]
        _require(bool(parts), "OVERRIDE_KEY_INVALID", item)
        _require(parts[0] not in locked, "LOCKED_KEY_OVERRIDE_REFUSED", parts[0])
        _require(parts[0] in ("page", "hero", "layout", "tokens"), "UNKNOWN_SCHEMA_KEY", parts[0])
        cur: Any = out
        for seg in parts[:-1]:
            if seg not in cur or not isinstance(cur[seg], dict):
                cur[seg] = {}
            cur = cur[seg]
        cur[parts[-1]] = _parse_scalar(raw_val)
    return out


def load_config(config_path: Path) -> tuple[dict[str, Any], frozenset[str], str]:
    raw_bytes = config_path.read_bytes()
    cfg_sha = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()
    cfg = _read_json(config_path)
    _check_allowed_keys(cfg, ALLOWED_CONFIG_TOP_KEYS, "config")
    _require(cfg.get("schema_version") == SCHEMA_VERSION, "CONFIG_SCHEMA_INVALID", str(cfg.get("schema_version")))
    _require(cfg.get("kind") == CONFIG_KIND, "CONFIG_KIND_INVALID", str(cfg.get("kind")))
    _require(cfg.get("template") == TEMPLATE_ID, "TEMPLATE_UNKNOWN", str(cfg.get("template")))
    _require(cfg.get("silent_visual_only") is True, "SILENT_VISUAL_REQUIRED", "silent_visual_only must be true")
    _require(cfg.get("allow_external_network") is False, "NETWORK_MUST_BE_OFF", "allow_external_network must be false")
    raw_locked = cfg.get("security_locked_keys")
    _require(isinstance(raw_locked, list) and all(isinstance(k, str) and k.strip() for k in raw_locked),
             "LOCKED_KEYS_INVALID")
    locked = frozenset(raw_locked) | DEFAULT_LOCKED
    layout = cfg.get("layout")
    _require(isinstance(layout, dict), "LAYOUT_REQUIRED")
    for k, (lo, hi) in LAYOUT_BOUNDS.items():
        val = layout.get(k)
        _require(type(val) is int and lo <= val <= hi, "LAYOUT_INVALID", f"{k}={val!r}")
    tokens = cfg.get("tokens")
    _require(isinstance(tokens, dict), "TOKENS_REQUIRED")
    for k in REQUIRED_TOKENS:
        val = _text(tokens.get(k), f"tokens.{k}")
        _require(bool(HEX_COLOR_RE.fullmatch(val)), "COLOR_INVALID", f"{k}={val}")
    floor_rgb = tuple(int(tokens["svg_floor"][i:i + 2], 16) for i in (1, 3, 5))
    _require(min(floor_rgb) >= 0x4A, "SVG_FLOOR_TOO_DARK", tokens["svg_floor"])
    page = cfg.get("page")
    _require(isinstance(page, dict), "PAGE_DEFAULTS_REQUIRED")
    _check_allowed_keys(page, ALLOWED_PAGE_KEYS, "config.page")
    _require(page.get("audience") in AUDIENCES, "AUDIENCE_INVALID", str(page.get("audience")))
    _require(bool(LANG_RE.fullmatch(_text(page.get("lang"), "page.lang"))), "LANG_INVALID")
    _text(page.get("favicon"), "page.favicon")
    return cfg, locked, cfg_sha


def _validate_decision_widget(widget: Any, seen_ids: set[str]) -> dict[str, Any]:
    _require(isinstance(widget, dict), "DECISION_WIDGET_INVALID")
    _check_id(widget.get("id"), seen_ids, "decision_widget")
    _text(widget.get("title"), "decision_widget.title")
    options = widget.get("options")
    _require(isinstance(options, list) and len(options) >= 2, "DECISION_OPTIONS_MIN_2")
    opt_ids: set[str] = set()
    for opt in options:
        _require(isinstance(opt, dict), "DECISION_OPTION_INVALID")
        _check_id(opt.get("option_id"), opt_ids, "option_id")
        _text(opt.get("label"), "option.label")
        _require(opt.get("tier") in ("S", "A", "B", "C", "D"), "OPTION_TIER_INVALID")
        _require(type(opt.get("score")) in (int, float) and 0 <= opt["score"] <= 100, "OPTION_SCORE_INVALID")
        _require(type(opt.get("strength")) is int and 1 <= opt["strength"] <= 5, "OPTION_STRENGTH_INVALID")
        facets = opt.get("facets")
        _require(isinstance(facets, list) and len(facets) >= 3, "OPTION_FACETS_MIN_3")
        for f in facets:
            _require(isinstance(f, dict), "FACET_INVALID")
            _text(f.get("facet"), "facet.facet")
            _text(f.get("label"), "facet.label")
            _require(type(f.get("value")) in (int, float) and 0 <= f["value"] <= 100, "FACET_VALUE_INVALID")
            _require(type(f.get("weight")) in (int, float) and 0 < f["weight"] <= 1.0, "FACET_WEIGHT_INVALID")
    return widget


def load_effective_model(config_path: Path, input_path: Path, overrides: Sequence[str] = ()) -> dict[str, Any]:
    cfg, locked, cfg_sha = load_config(config_path)
    doc = _read_json(input_path)
    for k in locked.intersection(doc.keys() - {"schema_version", "kind"}):
        raise ArtifactError("LOCKED_KEY_OVERRIDE_REFUSED", k)
    _check_allowed_keys(doc, ALLOWED_INPUT_TOP_KEYS, "input")
    _require(doc.get("schema_version") == SCHEMA_VERSION, "INPUT_SCHEMA_INVALID")
    _require(doc.get("kind") == INPUT_KIND, "INPUT_KIND_INVALID")

    merged = copy.deepcopy(cfg)
    page = dict(cfg["page"])
    if isinstance(doc.get("page"), dict):
        _check_allowed_keys(doc["page"], ALLOWED_PAGE_KEYS, "input.page")
        page.update(doc["page"])
    merged["page"] = page
    merged["hero"] = copy.deepcopy(doc.get("hero") or {})
    merged["tabs"] = copy.deepcopy(doc.get("tabs") or [])
    merged["config_sha256"] = cfg_sha

    if overrides:
        merged = _apply_overrides(merged, overrides, locked)

    p = merged["page"]
    _check_allowed_keys(p, ALLOWED_PAGE_KEYS, "page")
    _text(p.get("title"), "page.title")
    _require(p.get("audience") in AUDIENCES, "AUDIENCE_INVALID")
    _require(bool(LANG_RE.fullmatch(_text(p.get("lang"), "page.lang"))), "LANG_INVALID")
    hero = merged["hero"]
    _require(isinstance(hero, dict), "HERO_REQUIRED")
    _check_allowed_keys(hero, ALLOWED_HERO_KEYS, "hero")
    _text(hero.get("h1", p["title"]), "hero.h1")
    tabs = merged["tabs"]
    _require(isinstance(tabs, list) and len(tabs) >= 1, "TABS_REQUIRED")

    tab_ids: set[str] = set()
    card_ids: set[str] = set()
    widget_ids: set[str] = set()
    for tab in tabs:
        _require(isinstance(tab, dict), "TAB_INVALID")
        _check_allowed_keys(tab, ALLOWED_TAB_KEYS, "tab")
        _check_id(tab.get("id"), tab_ids, "tab")
        _text(tab.get("label"), "tab.label")
        _require(tab.get("hue", "primary") in HUES, "TAB_HUE_UNKNOWN")
        rec = tab.get("recovery")
        if rec is not None:
            _require(isinstance(rec, dict), "RECOVERY_INVALID")
            for rk in ("current", "next_cue", "claim_limit"):
                _text(rec.get(rk), f"recovery.{rk}")
        if "decision_widget" in tab:
            _validate_decision_widget(tab["decision_widget"], widget_ids)
        for card in tab.get("cards", []):
            _require(isinstance(card, dict), "CARD_INVALID")
            _check_allowed_keys(card, ALLOWED_CARD_KEYS, f"card:{card.get('id', '?')}")
            _check_id(card.get("id"), card_ids, "card")
            _text(card.get("title"), "card.title")
            _require(card.get("hue", tab.get("hue", "primary")) in HUES, "CARD_HUE_UNKNOWN")
            if "table" in card:
                tbl = card["table"]
                _require(isinstance(tbl, dict) and isinstance(tbl.get("columns"), list) and bool(tbl["columns"]),
                         "TABLE_INVALID")
                width = len(tbl["columns"])
                for row in tbl.get("rows", []):
                    _require(isinstance(row, list) and len(row) == width, "TABLE_WIDTH_MISMATCH")
    return merged


CSS_TEMPLATE = """*{box-sizing:border-box}
html,body{margin:0;max-width:100%;overflow-x:hidden;background:var(--bg);color:var(--ink)}
body{font:15px/1.62 Inter,"IBM Plex Sans KR","Noto Sans KR",system-ui,sans-serif;letter-spacing:-.01em;word-break:keep-all;overflow-wrap:anywhere}
main{width:100%;max-width:var(--max-width);min-width:0;margin:auto;padding:22px 20px 72px}
.hero{min-width:0;background:linear-gradient(135deg,#151515,#0e0e0e);border:1px solid var(--line);border-radius:var(--hero-radius);padding:30px;margin-bottom:14px;position:relative;overflow:hidden;isolation:isolate}
.hero::after{content:"";position:absolute;right:-90px;top:-120px;width:280px;height:280px;border:44px solid rgba(244,66,0,.11);border-radius:50%;z-index:-1}
.hero h1{font-size:clamp(26px,4.6vw,44px);line-height:1.08;margin:0;letter-spacing:-.04em;max-width:820px;color:var(--bright)}
.hero p{max-width:760px;color:var(--muted);font-size:16px;margin:14px 0}
.capsule,.pill{display:inline-flex;align-items:center;gap:6px;max-width:100%;border-radius:999px;font-weight:800}
.capsule{padding:6px 12px;border:1px solid #713018;color:#ff8d65;font:700 11px/1.2 ui-monospace,SFMono-Regular,Consolas,monospace;letter-spacing:.05em;margin-bottom:14px}
.pill{font-size:12px;padding:4px 10px;border:1px solid var(--line);margin:3px 6px 2px 0;background:var(--card2);color:var(--ink)}
.recovery-rail{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));margin:0 0 12px;border:1px solid var(--svg-floor);border-radius:14px;background:#101010;overflow:hidden}
.recovery-field{padding:11px 14px;min-width:0}
.recovery-field+.recovery-field{border-left:1px solid var(--line)}
.recovery-field span{display:block;color:#999;font:800 10px/1.2 ui-monospace,Consolas,monospace;letter-spacing:.1em;text-transform:uppercase}
.recovery-field strong{display:block;margin-top:4px;font-size:12.5px;line-height:1.38;color:var(--bright);overflow-wrap:anywhere}
.tabs{display:flex;min-width:0;gap:7px;flex-wrap:wrap;position:sticky;top:0;z-index:50;padding:10px 0;background:rgba(10,10,10,.96);backdrop-filter:blur(8px);border-bottom:1px solid #1f1f1f}
button{min-width:0;max-width:100%;border:1px solid var(--line);background:#151515;color:var(--ink);border-radius:999px;padding:9px 14px;font-weight:800;font-size:13.5px;cursor:pointer;overflow-wrap:anywhere}
button:hover{border-color:#787878}
button[aria-selected="true"],button[aria-pressed="true"]{background:var(--primary);border-color:var(--primary);color:#080808}
:focus-visible{outline:3px solid var(--ai);outline-offset:2px}
[hidden]{display:none!important}
.focus-controls{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin:12px 0;padding:8px 12px;border:1px solid var(--line);border-radius:13px;background:#0e0e0e}
.focus-controls__label{color:var(--muted);font:800 10px/1.2 ui-monospace,Consolas,monospace;letter-spacing:.08em;text-transform:uppercase}
.focus-controls__actions{display:flex;flex-wrap:wrap;gap:7px}
.focus-controls button{padding:6px 11px;font-size:11.5px;background:#171717}
.focus-controls button[aria-pressed="true"]{background:var(--primary);border-color:var(--primary);color:#080808}
.tab{display:none;min-width:0}
.tab.active{display:block}
.status-banner{display:flex;justify-content:space-between;gap:14px;align-items:center;border:1px solid #74401e;background:#21140d;border-radius:15px;padding:13px 16px;margin:13px 0}
.status-banner.current{border-color:#28633a;background:#102317}
.status-banner__badge{font:900 11px/1.2 ui-monospace,Consolas,monospace;letter-spacing:.06em;padding:5px 10px;border-radius:999px;border:1px solid #28633a;color:#a4edb2;background:#0c1c12;white-space:nowrap}
.cost-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:13px 0}
.cost-card{--accent:var(--primary);border:1px solid var(--line);border-top:3px solid var(--accent);border-radius:14px;background:var(--card);padding:13px 14px;min-width:0}
.cost-card .metric{font:900 clamp(22px,3vw,32px)/1.05 ui-monospace,Consolas,monospace;color:var(--accent);font-variant-numeric:tabular-nums;margin-top:6px}
.cost-card .metric-label{font-size:12px;color:var(--muted);margin-top:6px}
.evidence-tag{display:inline-flex;border:1px solid var(--line);border-radius:999px;padding:2px 8px;margin-top:8px;font:800 10px/1.2 ui-monospace,Consolas,monospace;letter-spacing:.04em;text-transform:uppercase}
.evidence-tag.confirmed{background:#12321d;color:#a4edb2;border-color:#28633a}
.evidence-tag.hypothesis{background:#332812;color:#ffd98b;border-color:#765b21}
.evidence-tag.unknown{background:#351820;color:#ff9aaa;border-color:#743344}
.timeline{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:13px 0}
.timeline-step{border:1px solid var(--line);border-radius:12px;padding:11px 12px;background:#141414}
.timeline-step.active{border-color:var(--primary);background:#20120d}
.timeline-step b{display:block;color:#ff8d65;font:900 11px/1.2 ui-monospace,Consolas,monospace}
.timeline-step strong{display:block;margin-top:5px;font-size:13.5px;color:var(--bright)}
.timeline-step small{display:block;margin-top:4px;color:var(--muted);font-size:12px}
.spine-flow{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:18px;margin:14px 0}
.spine-node{position:relative;border:1px solid var(--svg-floor);border-radius:13px;padding:12px 10px;text-align:center;background:#141414}
.spine-node:not(:last-child)::after{content:"→";position:absolute;right:-15px;top:50%;transform:translateY(-50%);color:#9b9b9b;font-weight:900}
.spine-node strong{display:block;font-size:13px;color:var(--bright)}
.spine-node small{display:block;color:var(--muted);margin-top:4px;font-size:11.5px}
.route-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:13px 0}
.route-card{border:1px solid var(--line);border-radius:14px;padding:13px 14px;background:var(--card)}
.route-card.primary{border-color:var(--primary)}.route-card.branch{border-color:var(--ai)}.route-card.backup{border-color:var(--warn)}
.route-card strong{display:block;color:var(--bright);margin-top:4px}
.route-card small{display:block;color:var(--muted);margin-top:5px;font-size:12.5px}
.card{--accent:var(--primary);background:var(--card);border:1px solid var(--line);border-left:5px solid var(--accent);border-radius:var(--card-radius);padding:18px 20px;margin:14px 0}
.me{--accent:var(--me)}.be{--accent:var(--be)}.ai{--accent:var(--ai)}.fe{--accent:var(--fe)}.hot{--accent:var(--primary)}
h2{margin:0 0 8px;font-size:21px;line-height:1.35;letter-spacing:-.025em;color:var(--bright)}
h3{margin:12px 0 6px;font-size:16px;color:var(--bright)}
p{margin:7px 0;white-space:pre-line}
.eyebrow{font:800 11px/1.2 ui-monospace,Consolas,monospace;letter-spacing:.09em;text-transform:uppercase;color:color-mix(in srgb,var(--accent),white 25%);margin-bottom:6px}
.callout{background:#20140f;border:1px solid #62301d;border-radius:13px;padding:12px 15px;margin:10px 0}
.formula{font:700 13px/1.6 ui-monospace,Consolas,monospace;background:#0c0c0c;border:1px dashed #6a6a6a;padding:11px 14px;border-radius:12px;overflow-x:auto;margin:10px 0;color:#e6f6ff}
.bilingual{border-radius:13px;padding:12px 15px;margin:9px 0;background:var(--card2);border:1px solid #3e3e3e}
.bilingual.ko{border-left:3px solid var(--fe)}.bilingual.en{border-left:3px solid var(--ai)}
.do-dont{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:11px 0}
.do,.dont{border-radius:12px;padding:11px 13px;border:1px solid var(--line)}
.do{background:#102317;border-color:#265436}.dont{background:#291315;border-color:#63292f}
.do ul,.dont ul{margin:6px 0 0;padding-left:18px}
.do-title{color:var(--ok);font:900 11px/1.2 ui-monospace,Consolas,monospace;letter-spacing:.08em}
.dont-title{color:var(--crit);font:900 11px/1.2 ui-monospace,Consolas,monospace;letter-spacing:.08em}
.tablewrap{overflow-x:auto;margin:12px 0}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th,td{padding:9px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--muted);font-size:11.5px;text-transform:uppercase;letter-spacing:.04em}
details{border-top:1px solid var(--line);padding:10px 0;margin-top:8px}
summary{cursor:pointer;font-weight:800;color:var(--bright);overflow-wrap:anywhere}
details[open] summary{color:var(--ai)}
.decision-box{background:#0f0f0f;border:1px solid var(--svg-floor);border-radius:18px;padding:18px 20px;margin:14px 0}
.decision-switch{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
.decision-hero{display:flex;flex-wrap:wrap;gap:16px;align-items:center;padding:12px 14px;border:1px solid var(--line);border-radius:14px;background:var(--card);margin:10px 0}
.decision-charts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:12px 0}
.decision-fig{margin:0;border:1px solid var(--svg-floor);border-radius:14px;background:#0b0b0b;padding:12px}
.decision-fig figcaption{font:700 11.5px/1.3 ui-monospace,Consolas,monospace;color:var(--muted);margin-bottom:8px}
.decision-fig svg{display:block;width:100%;height:auto}
.trade-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px;margin:12px 0}
.trade-tile{border:1px solid var(--line);border-radius:12px;background:#141414;padding:11px 12px}
.trade-tile strong{display:block;font-size:12px;color:var(--ai);margin-bottom:4px}
.trade-tile p{margin:0;font-size:12.5px;color:var(--ink)}
.footer{color:var(--muted);font-size:12px;text-align:center;margin-top:32px;padding-top:14px;border-top:1px solid var(--line)}
@media(max-width:__BREAKPOINT__px){
 .hero{padding:22px}.cost-grid,.timeline{grid-template-columns:repeat(2,minmax(0,1fr))}
 .route-grid,.do-dont,.decision-charts,.trade-grid{grid-template-columns:1fr}
 .spine-flow{grid-template-columns:1fr;gap:10px}
 .spine-node:not(:last-child)::after{content:"↓";right:auto;left:50%;top:auto;bottom:-14px;transform:translateX(-50%)}
 .recovery-rail{grid-template-columns:1fr}.recovery-field+.recovery-field{border-left:0;border-top:1px solid var(--line)}
 .tabs{position:static;display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
 .tabs button{width:100%;padding:10px 8px;min-height:44px}
 .tabs button:last-child:nth-child(odd){grid-column:1/-1}
}
@media(max-width:560px){
 .cost-grid,.timeline{grid-template-columns:1fr}
 .status-banner{flex-direction:column;align-items:flex-start}
 .tablewrap.table-cards{overflow:visible}
 .table-cards table,.table-cards tbody,.table-cards tr,.table-cards td{display:block;width:100%}
 .table-cards thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap}
 .table-cards tr{margin:0 0 11px;padding:8px 10px;border:1px solid var(--line);border-radius:12px;background:#0d0d0d}
 .table-cards td{display:grid;grid-template-columns:minmax(84px,.42fr) minmax(0,1fr);gap:8px;padding:6px 0;border-bottom:1px solid #252525}
 .table-cards td:last-child{border-bottom:0}
 .table-cards td::before{content:attr(data-label);color:var(--muted);font:800 10px/1.3 ui-monospace,Consolas,monospace;text-transform:uppercase}
}
@media print{nav,.focus-controls,.decision-switch{display:none!important}.tab{display:block!important}.card,.hero,.decision-box{break-inside:avoid}}
"""

JS_TEMPLATE = """(() => {
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const TIER_COLORS = { S: '#F59E0B', A: '#6CC5DC', B: '#7CC98B', C: '#F5A65B', D: '#FF6B6B' };
  const FACET_COLORS = ['#F5A65B', '#6CC5DC', '#7CC98B', '#B79DF2', '#F472B6'];
  const all = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const tabs = all('.tabs [role="tab"]');
  const railCurrent = document.getElementById('rail-current');
  const railNext = document.getElementById('rail-next');
  const railLimit = document.getElementById('rail-limit');
  const recoveryData = JSON.parse(document.getElementById('recovery-index')?.textContent || '{}');

  function selectTab(id) {
    const selected = tabs.find(t => t.dataset.tab === id) || tabs[0];
    if (!selected) return;
    const key = selected.dataset.tab;
    for (const tab of tabs) {
      const panel = document.getElementById(tab.getAttribute('aria-controls'));
      const active = tab === selected;
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
      if (panel) {
        panel.classList.toggle('active', active);
        panel.hidden = !active;
      }
    }
    const rec = recoveryData[key];
    if (rec && railCurrent && railNext && railLimit) {
      railCurrent.textContent = rec.current;
      railNext.textContent = rec.next_cue;
      railLimit.textContent = rec.claim_limit;
    }
  }

  function activate(tab) {
    selectTab(tab.dataset.tab);
    if (history.replaceState) history.replaceState(null, '', '#' + tab.dataset.tab);
  }

  tabs.forEach((tab, idx) => {
    tab.addEventListener('click', () => activate(tab));
    tab.addEventListener('keydown', (ev) => {
      const last = tabs.length - 1;
      const nextIdx = { ArrowLeft: idx ? idx - 1 : last, ArrowRight: idx === last ? 0 : idx + 1, Home: 0, End: last }[ev.key];
      if (!Number.isInteger(nextIdx)) return;
      ev.preventDefault();
      activate(tabs[nextIdx]);
      tabs[nextIdx].focus();
    });
  });

  function followHash() {
    const req = (location.hash || '').replace(/^#/, '');
    selectTab(tabs.some(t => t.dataset.tab === req) ? req : (tabs[0]?.dataset.tab || ''));
  }
  window.addEventListener('hashchange', followHash);
  followHash();

  const btnExpand = document.getElementById('btn-expand-all');
  const btnCollapse = document.getElementById('btn-collapse-all');
  if (btnExpand) btnExpand.addEventListener('click', () => all('details').forEach(d => { d.open = true; }));
  if (btnCollapse) btnCollapse.addEventListener('click', () => all('details').forEach(d => { d.open = false; }));

  const langBtns = all('[data-lang-mode]');
  function setLangMode(mode) {
    langBtns.forEach(b => b.setAttribute('aria-pressed', String(b.dataset.langMode === mode)));
    all('.bilingual').forEach(box => {
      const show = mode === 'both' || box.classList.contains(mode);
      box.hidden = !show;
    });
  }
  langBtns.forEach(b => b.addEventListener('click', () => setLangMode(b.dataset.langMode)));

  function svgEl(tag, attrs = {}, kids = []) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) el.setAttribute(k, String(v));
    for (const kid of kids) {
      if (kid === null || kid === undefined) continue;
      el.appendChild(typeof kid === 'string' ? document.createTextNode(kid) : kid);
    }
    return el;
  }

  function h(tag, attrs = {}, kids = []) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined) continue;
      if (k === 'class') el.className = v;
      else if (k === 'onclick') el.addEventListener('click', v);
      else el.setAttribute(k, String(v));
    }
    for (const kid of kids) {
      if (kid === null || kid === undefined) continue;
      el.appendChild(typeof kid === 'string' ? document.createTextNode(kid) : kid);
    }
    return el;
  }

  function buildGauge(opt) {
    const score = Math.max(0, Math.min(100, Number(opt.score) || 0));
    const col = TIER_COLORS[opt.tier] || '#6CC5DC';
    const r = 34, cx = 44, cy = 44, circ = 2 * Math.PI * r;
    const dash = ((score / 100) * circ).toFixed(1);
    return svgEl('svg', {
      viewBox: '0 0 88 88', width: 88, height: 88, role: 'img', 'data-exact-diagram': 'true',
      'aria-label': `${opt.label} score ${score} ${opt.tier}-TIER`,
    }, [
      svgEl('circle', { cx, cy, r, fill: 'none', stroke: '#4A4A4A', 'stroke-width': 7 }),
      svgEl('circle', { cx, cy, r, fill: 'none', stroke: col, 'stroke-width': 7, 'stroke-linecap': 'round',
        'stroke-dasharray': `${dash} ${circ.toFixed(1)}`, transform: `rotate(-90 ${cx} ${cy})` }),
      svgEl('text', { x: cx, y: 43, 'text-anchor': 'middle', fill: '#FFFFFF', 'font-size': 20, 'font-weight': 800 }, String(score)),
      svgEl('text', { x: cx, y: 58, 'text-anchor': 'middle', fill: col, 'font-size': 10, 'font-weight': 800 }, `${opt.tier}-TIER`),
    ]);
  }

  function buildRadar(focus, baseline) {
    const facets = focus.facets || [];
    const baseMap = new Map((baseline?.facets || []).map(f => [f.facet, f]));
    const cx = 185, cy = 126, maxR = 76, n = facets.length;
    const pt = (i, frac) => {
      const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
      return [cx + Math.cos(a) * maxR * frac, cy + Math.sin(a) * maxR * frac];
    };
    const poly = (vals) => vals.map((v, i) => pt(i, Math.max(0, Math.min(100, v)) / 100).map(x => x.toFixed(1)).join(',')).join(' ');
    const layers = [0.25, 0.5, 0.75, 1.0].map(lv =>
      svgEl('polygon', { points: poly(facets.map(() => lv * 100)), fill: 'none', stroke: lv === 1 ? '#6A6A6A' : '#4A4A4A', 'stroke-width': lv === 1 ? 1.2 : 0.9 })
    );
    facets.forEach((f, i) => {
      const [x2, y2] = pt(i, 1);
      const [lx, ly] = pt(i, 1.24);
      const anchor = Math.abs(lx - cx) < 14 ? 'middle' : (lx > cx ? 'start' : 'end');
      layers.push(svgEl('line', { x1: cx, y1: cy, x2: x2.toFixed(1), y2: y2.toFixed(1), stroke: '#4A4A4A', 'stroke-width': 1 }));
      layers.push(svgEl('text', { x: lx.toFixed(1), y: (ly + 4).toFixed(1), 'text-anchor': anchor, fill: '#E8E8E8', 'font-size': 10.5, 'font-weight': 700 },
        `${f.label} (${f.value})`));
    });
    if (baseline) {
      const bVals = facets.map(f => Number(baseMap.get(f.facet)?.value || 0));
      layers.push(svgEl('polygon', { points: poly(bVals), fill: 'rgba(148,163,184,0.14)', stroke: '#94A3B8', 'stroke-width': 1.6, 'stroke-dasharray': '4 3' }));
    }
    const fCol = TIER_COLORS[focus.tier] || '#6CC5DC';
    const fVals = facets.map(f => Number(f.value || 0));
    layers.push(svgEl('polygon', { points: poly(fVals), fill: 'rgba(108,197,220,0.22)', stroke: fCol, 'stroke-width': 2.2 }));
    fVals.forEach((v, i) => {
      const [px, py] = pt(i, Math.max(0, Math.min(100, v)) / 100);
      layers.push(svgEl('circle', { cx: px.toFixed(1), cy: py.toFixed(1), r: 3.6, fill: fCol, stroke: '#0A0A0A', 'stroke-width': 1.2 }));
    });
    return svgEl('svg', {
      viewBox: '0 0 370 252', role: 'img', 'data-exact-diagram': 'true',
      'aria-label': `5-axis radar comparison for ${focus.label}`,
    }, layers);
  }

  function buildDelta(focus, baseline) {
    const facets = focus.facets || [];
    const baseMap = new Map((baseline?.facets || []).map(f => [f.facet, f]));
    const items = [];
    items.push(svgEl('text', { x: 8, y: 15, fill: '#C8C8C8', 'font-size': 10.5, 'font-weight': 700 },
      `가중 기여도 합계 (${focus.score} / 100)`));
    const barX = 8, barY = 23, barW = 344, barH = 22;
    items.push(svgEl('rect', { x: barX, y: barY, width: barW, height: barH, rx: 4, fill: '#161616', stroke: '#4A4A4A', 'stroke-width': 1 }));
    let cur = barX;
    facets.forEach((f, idx) => {
      const contrib = Number(f.value) * Number(f.weight);
      const w = Math.max(0, Math.min(barX + barW - cur, (contrib / 100) * barW));
      const col = FACET_COLORS[idx % FACET_COLORS.length];
      if (w > 0.5) {
        items.push(svgEl('rect', { x: cur.toFixed(1), y: barY + 1, width: w.toFixed(1), height: barH - 2, fill: col }));
        if (w >= 26) {
          items.push(svgEl('text', { x: (cur + w / 2).toFixed(1), y: barY + 15, 'text-anchor': 'middle', fill: '#0A0A0A', 'font-size': 9.5, 'font-weight': 800 }, contrib.toFixed(1)));
        }
        cur += w;
      }
    });
    const zeroX = baseline ? 205 : 100, maxSpan = baseline ? 105 : 210;
    items.push(svgEl('text', { x: 8, y: 68, fill: '#C8C8C8', 'font-size': 10.5, 'font-weight': 700 },
      baseline ? `축별 격차 Δ (선택안 - 대조안)` : '축별 절대 점수'));
    if (baseline) {
      items.push(svgEl('line', { x1: zeroX, y1: 76, x2: zeroX, y2: 76 + facets.length * 30, stroke: '#6E7A8A', 'stroke-width': 1.2, 'stroke-dasharray': '3 2' }));
    }
    facets.forEach((f, i) => {
      const y = 80 + i * 30;
      const v = Number(f.value), bv = Number(baseMap.get(f.facet)?.value || 0);
      const delta = baseline ? v - bv : v;
      const span = (Math.min(100, Math.abs(delta)) / 100) * maxSpan;
      const rx = baseline ? (delta >= 0 ? zeroX : zeroX - span) : zeroX;
      const col = baseline ? (delta > 0 ? '#7CC98B' : delta < 0 ? '#FF6B6B' : '#9CA3AF') : FACET_COLORS[i % FACET_COLORS.length];
      items.push(svgEl('text', { x: 8, y: y + 13, fill: '#E8E8E8', 'font-size': 11, 'font-weight': 600 }, f.label));
      items.push(svgEl('rect', { x: baseline ? zeroX - maxSpan : zeroX, y: y + 2, width: baseline ? maxSpan * 2 : maxSpan, height: 15, rx: 3, fill: '#141414', stroke: '#4A4A4A', 'stroke-width': 0.9 }));
      if (span > 0.5) items.push(svgEl('rect', { x: rx.toFixed(1), y: y + 3, width: span.toFixed(1), height: 13, rx: 2, fill: col }));
      items.push(svgEl('text', { x: 352, y: y + 13, 'text-anchor': 'end', fill: col, 'font-size': 11, 'font-weight': 800 }, baseline ? (delta > 0 ? `+${delta}` : String(delta)) : String(v)));
    });
    return svgEl('svg', {
      viewBox: `0 0 360 ${88 + facets.length * 30}`, role: 'img', 'data-exact-diagram': 'true',
      'aria-label': `ROI weighted contribution and delta chart for ${focus.label}`,
    }, items);
  }

  all('[data-decision-widget]').forEach(container => {
    const dataNode = document.getElementById('data-' + container.dataset.decisionWidget);
    if (!dataNode) return;
    const spec = JSON.parse(dataNode.textContent);
    const state = { focusId: spec.options[0].option_id, baseId: spec.options[1]?.option_id || null };

    function render() {
      const focus = spec.options.find(o => o.option_id === state.focusId) || spec.options[0];
      const others = spec.options.filter(o => o.option_id !== focus.option_id);
      const baseline = others.find(o => o.option_id === state.baseId) || others[0] || null;
      const deltaScore = baseline ? focus.score - baseline.score : 0;

      const focusRow = h('div', { class: 'decision-switch', role: 'group', 'aria-label': '후보 선택' },
        spec.options.map(o => h('button', {
          type: 'button', 'aria-pressed': String(o.option_id === focus.option_id),
          onclick: () => { state.focusId = o.option_id; if (state.baseId === o.option_id) state.baseId = null; render(); },
        }, [`${o.label} (${o.score})`]))
      );
      const baseRow = others.length > 1 ? h('div', { class: 'decision-switch', role: 'group', 'aria-label': '대조 대상 선택' }, [
        h('span', { class: 'pill' }, ['대조 기준:']),
        ...others.map(o => h('button', {
          type: 'button', 'aria-pressed': String(baseline && o.option_id === baseline.option_id),
          onclick: () => { state.baseId = o.option_id; render(); },
        }, [`vs ${o.label} (${o.score})`])),
      ]) : null;

      const hero = h('div', { class: 'decision-hero' }, [
        buildGauge(focus),
        h('div', {}, [
          h('strong', { style: 'font-size:17px;color:#fff' }, [focus.label]),
          h('div', { style: 'margin-top:4px;color:#b3b3b3;font-size:13px' }, [
            `강도 ${'★'.repeat(focus.strength)}${'☆'.repeat(5 - focus.strength)} (${focus.strength}/5)` +
            (baseline ? `  ·  대조 격차 ${deltaScore >= 0 ? '+' : ''}${deltaScore}점` : ''),
          ]),
          h('p', { style: 'margin:6px 0 0;font-size:13.5px' }, [focus.recommendation_reason || '']),
        ]),
      ]);

      const charts = h('div', { class: 'decision-charts' }, [
        h('figure', { class: 'decision-fig' }, [h('figcaption', {}, ['5축 레이더 비교 (실선: 선택안 · 점선: 대조안)']), buildRadar(focus, baseline)]),
        h('figure', { class: 'decision-fig' }, [h('figcaption', {}, ['가중 ROI 기여도 & 축별 트레이드오프 Δ']), buildDelta(focus, baseline)]),
      ]);

      const tiles = h('div', { class: 'trade-grid' }, [
        ['단기 ROI', focus.short_roi], ['장기 ROI', focus.long_roi], ['핵심 장점', focus.advantages],
        ['리스크 · 단점', focus.disadvantages], ['한계 상보 (뒤집힘 기준)', focus.counter_limit], ['롤백 경로', focus.rollback],
      ].filter(([, v]) => v).map(([k, v]) => h('div', { class: 'trade-tile' }, [h('strong', {}, [k]), h('p', {}, [v])])));

      container.replaceChildren(...[focusRow, baseRow, hero, charts, tiles].filter(Boolean));
    }
    render();
  });
})();
"""


def _render_table(tbl: Mapping[str, Any]) -> str:
    cols = tbl["columns"]
    thead = "".join(f'<th scope="col">{escape(str(c))}</th>' for c in cols)
    body_rows = []
    for row in tbl.get("rows", []):
        tds = "".join(
            f'<td data-label="{escape(str(cols[idx]))}">{escape(str(cell))}</td>'
            for idx, cell in enumerate(row)
        )
        body_rows.append(f"<tr>{tds}</tr>")
    return (
        '<div class="tablewrap table-cards" tabindex="0">'
        f"<table><thead><tr>{thead}</tr></thead><tbody>{''.join(body_rows)}</tbody></table>"
        "</div>"
    )


def _render_card(card: Mapping[str, Any], tab_hue: str) -> str:
    uid = card["id"]
    hue = card.get("hue", tab_hue)
    accent = "hot" if hue == "primary" else hue
    parts = [f'<article class="card {accent}" id="card-{escape(uid)}">']
    if "eyebrow" in card:
        parts.append(f'<div class="eyebrow">{escape(card["eyebrow"])}</div>')
    parts.append(f'<h2>{escape(card["title"])}</h2>')
    if "body" in card:
        parts.append(f'<p>{escape(card["body"])}</p>')
    if "formula" in card:
        parts.append(f'<div class="formula">{escape(card["formula"])}</div>')
    if "ko" in card:
        parts.append(f'<div class="bilingual ko" lang="ko"><div class="eyebrow">KO</div><p>{escape(card["ko"])}</p></div>')
    if "en" in card:
        parts.append(f'<div class="bilingual en" lang="en"><div class="eyebrow">EN</div><p>{escape(card["en"])}</p></div>')
    if "callout" in card:
        parts.append(f'<div class="callout">{escape(card["callout"])}</div>')
    if "do_items" in card or "dont_items" in card:
        do_li = "".join(f"<li>{escape(x)}</li>" for x in card.get("do_items", []))
        dont_li = "".join(f"<li>{escape(x)}</li>" for x in card.get("dont_items", []))
        parts.append(
            '<div class="do-dont">'
            f'<div class="do"><div class="do-title">DO</div><ul>{do_li}</ul></div>'
            f'<div class="dont"><div class="dont-title">DON\'T</div><ul>{dont_li}</ul></div>'
            "</div>"
        )
    if "table" in card:
        parts.append(_render_table(card["table"]))
    if "details" in card:
        det = card["details"]
        parts.append(
            f'<details id="fold-{escape(uid)}"><summary>{escape(det["summary"])}</summary>'
            f'<p>{escape(det["body"])}</p></details>'
        )
    parts.append("</article>")
    return "\n".join(parts)


def render_html(model: Mapping[str, Any]) -> str:
    page = model["page"]
    hero = model["hero"]
    tabs = model["tabs"]
    tokens_css = "".join(f"--{k.replace('_', '-')}:{v};" for k, v in model["tokens"].items())
    layout_css = "".join(f"--{k.replace('_', '-')}:{v}px;" for k, v in model["layout"].items())
    css = CSS_TEMPLATE.replace("__BREAKPOINT__", str(model["layout"]["mobile_breakpoint"]))
    title = escape(page["title"])

    recovery_map: dict[str, dict[str, str]] = {}
    has_bilingual = False
    for tab in tabs:
        if "recovery" in tab:
            recovery_map[tab["id"]] = tab["recovery"]
        for c in tab.get("cards", []):
            if "ko" in c or "en" in c:
                has_bilingual = True

    first_rec = recovery_map.get(tabs[0]["id"], {
        "current": tabs[0]["label"],
        "next_cue": "Inspect cards and disclosures below",
        "claim_limit": "Visual brief only; verify runtime claims independently",
    })

    parts = [
        "<!doctype html>",
        f'<html lang="{escape(page["lang"])}" data-template="{escape(model["template"])}" data-render-mode="silent-visual-offline">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta name="color-scheme" content="dark">',
        f'<!-- audience: {escape(page["audience"])} | config_sha256: {escape(model["config_sha256"])} -->',
        f"<title>{title}</title>",
        f"<style>\n:root{{{tokens_css}{layout_css}}}\n{css}</style>",
        "</head>",
        "<body>",
        "<main>",
        '<header class="hero">',
    ]
    if "capsule" in hero:
        parts.append(f'<span class="capsule">{escape(hero["capsule"])}</span>')
    parts.append(f'<h1>{escape(hero.get("h1", page["title"]))}</h1>')
    if "p" in hero:
        parts.append(f'<p>{escape(hero["p"])}</p>')
    for tag in hero.get("tags", []):
        parts.append(f'<span class="pill">{escape(tag)}</span>')
    parts.append("</header>")

    parts.append(
        '<section class="recovery-rail" aria-label="Attention recovery rail">'
        f'<div class="recovery-field"><span>CURRENT</span><strong id="rail-current">{escape(first_rec["current"])}</strong></div>'
        f'<div class="recovery-field"><span>NEXT CUE</span><strong id="rail-next">{escape(first_rec["next_cue"])}</strong></div>'
        f'<div class="recovery-field"><span>CLAIM LIMIT</span><strong id="rail-limit">{escape(first_rec["claim_limit"])}</strong></div>'
        "</section>"
    )

    parts.append(f'<nav class="tabs" role="tablist" aria-label="{title}">')
    for idx, tab in enumerate(tabs):
        tid = escape(tab["id"])
        sel = "true" if idx == 0 else "false"
        tidx = "0" if idx == 0 else "-1"
        parts.append(
            f'<button type="button" role="tab" id="tab-{tid}" data-tab="{tid}" '
            f'aria-controls="panel-{tid}" aria-selected="{sel}" tabindex="{tidx}">{escape(tab["label"])}</button>'
        )
    parts.append("</nav>")

    lang_controls = ""
    if has_bilingual:
        lang_controls = (
            '<button type="button" data-lang-mode="both" aria-pressed="true">KO+EN</button>'
            '<button type="button" data-lang-mode="ko" aria-pressed="false">KO</button>'
            '<button type="button" data-lang-mode="en" aria-pressed="false">EN</button>'
        )
    parts.append(
        '<div class="focus-controls" role="region" aria-label="Visual reading controls">'
        '<span class="focus-controls__label">VISUAL FOCUS CONTROLS · SILENT ONLY</span>'
        '<div class="focus-controls__actions">'
        '<button type="button" id="btn-expand-all">모두 펼치기</button>'
        '<button type="button" id="btn-collapse-all">모두 접기</button>'
        f"{lang_controls}"
        "</div></div>"
    )

    widget_payloads: list[str] = []
    for idx, tab in enumerate(tabs):
        tid = escape(tab["id"])
        active = " active" if idx == 0 else ""
        hidden = "" if idx == 0 else " hidden"
        tab_hue = tab.get("hue", "primary")
        parts.append(
            f'<section class="tab{active}" id="panel-{tid}" data-tab="{tid}" '
            f'role="tabpanel" aria-labelledby="tab-{tid}" tabindex="0"{hidden}>'
        )
        if "status_banner" in tab:
            sb = tab["status_banner"]
            st_cls = " current" if sb.get("state") == "current" else ""
            parts.append(
                f'<div class="status-banner{st_cls}"><div>'
                f'<div class="eyebrow">{escape(sb.get("eyebrow", ""))}</div>'
                f'<strong>{escape(sb.get("title", ""))}</strong></div>'
                f'<span class="status-banner__badge">{escape(sb.get("badge", ""))}</span></div>'
            )
        if tab.get("telemetry"):
            parts.append('<div class="cost-grid">')
            for item in tab["telemetry"]:
                ihue = item.get("hue", tab_hue)
                cls = "hot" if ihue == "primary" else ihue
                ev = item.get("evidence", "confirmed")
                if ev not in EVIDENCE_KINDS:
                    ev = "unknown"
                parts.append(
                    f'<div class="cost-card {cls}">'
                    f'<div class="eyebrow">{escape(item.get("eyebrow", ""))}</div>'
                    f'<div class="metric">{escape(str(item.get("value", "")))}</div>'
                    f'<div class="metric-label">{escape(item.get("label", ""))}</div>'
                    f'<span class="evidence-tag {ev}">{escape(ev)}</span></div>'
                )
            parts.append("</div>")
        if tab.get("timeline"):
            parts.append('<div class="timeline">')
            for st in tab["timeline"]:
                act = " active" if st.get("active") else ""
                parts.append(
                    f'<div class="timeline-step{act}"><b>{escape(st.get("step", ""))}</b>'
                    f'<strong>{escape(st.get("title", ""))}</strong>'
                    f'<small>{escape(st.get("detail", ""))}</small></div>'
                )
            parts.append("</div>")
        if tab.get("spine_flow"):
            parts.append('<div class="spine-flow">')
            for node in tab["spine_flow"]:
                parts.append(
                    f'<div class="spine-node"><strong>{escape(node.get("title", ""))}</strong>'
                    f'<small>{escape(node.get("detail", ""))}</small></div>'
                )
            parts.append("</div>")
        if tab.get("routes"):
            parts.append('<div class="route-grid">')
            for rt in tab["routes"]:
                rk = rt.get("kind", "primary")
                if rk not in ROUTE_KINDS:
                    rk = "primary"
                parts.append(
                    f'<div class="route-card {rk}"><div class="eyebrow">{escape(rt.get("eyebrow", ""))}</div>'
                    f'<strong>{escape(rt.get("title", ""))}</strong>'
                    f'<small>{escape(rt.get("detail", ""))}</small></div>'
                )
            parts.append("</div>")
        if "decision_widget" in tab:
            dw = tab["decision_widget"]
            wid = escape(dw["id"])
            parts.append(
                f'<section class="decision-box" aria-label="{escape(dw["title"])}">'
                f'<div class="eyebrow">ROI &amp; DECISION COMPARISON</div>'
                f'<h2>{escape(dw["title"])}</h2>'
                f'<p style="color:var(--muted)">{escape(dw.get("subtitle", ""))}</p>'
                f'<div data-decision-widget="{wid}"></div></section>'
            )
            safe_json = json.dumps(dw, ensure_ascii=False).replace("</", "<\\/")
            widget_payloads.append(f'<script id="data-{wid}" type="application/json">{safe_json}</script>')
        for card in tab.get("cards", []):
            parts.append(_render_card(card, tab_hue))
        parts.append("</section>")

    parts.append('<footer class="footer">Self-contained offline visual brief · Zero external network · Silent visual mode</footer>')
    parts.append("</main>")
    safe_rec = json.dumps(recovery_map, ensure_ascii=False).replace("</", "<\\/")
    parts.append(f'<script id="recovery-index" type="application/json">{safe_rec}</script>')
    parts.extend(widget_payloads)
    parts.append(f"<script>\n{JS_TEMPLATE}</script>")
    parts.append("</body>\n</html>\n")
    return "\n".join(parts)


class _TagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.add(tag.lower())



_SVG_EPS = 0.5
_SVG_CONTAINERS = frozenset({"svg", "g", "a", "text", "tspan"})
_SVG_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_SVG_FONT_SIZE_RE = re.compile(r"font-size\s*:\s*([0-9.]+)\s*(?:px)?", re.IGNORECASE)
_SVG_FONT_FAMILY_RE = re.compile(r"font-family\s*:\s*([^;]+)", re.IGNORECASE)
_SVG_ANCHOR_RE = re.compile(r"text-anchor\s*:\s*(start|middle|end)", re.IGNORECASE)
_SVG_TRANSLATE_RE = re.compile(
    r"^\s*translate\(\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))(?:\s*[,\s]\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)))?\s*\)\s*$"
)
_SVG_MONO_HINT_RE = re.compile(r"mono|courier|consolas|menlo|fira\s*code|jetbrains", re.IGNORECASE)
_SVG_CSS_RISK_RE = re.compile(
    r"(?:letter-spacing|word-spacing|font-size|transform)\s*:", re.IGNORECASE
)


def _svg_num(val: str | None) -> float | None:
    if not val:
        return None
    s = val.strip().removesuffix("px").strip()
    if _SVG_NUM_RE.fullmatch(s):
        return float(s)
    return None


def _svg_parse_viewbox(raw: str | None) -> list[float] | None:
    if not raw:
        return None
    parts = re.split(r"[\s,]+", raw.strip())
    if len(parts) != 4:
        return None
    nums = [_svg_num(p) for p in parts]
    if any(n is None for n in nums):
        return None
    assert nums[2] is not None and nums[3] is not None
    if nums[2] <= 0 or nums[3] <= 0:
        return None
    return [float(n) for n in nums]  # type: ignore[arg-type]


def _svg_char_em(ch: str, mono: bool) -> float:
    if mono:
        return 0.56 if ord(ch) < 128 else 0.92
    if ord(ch) > 0x2E7F:
        return 0.92
    if ch in " ilIjtfr.,:;!'|`":
        return 0.24
    if ch in "mwMW@#%&":
        return 0.76
    if ch.isupper():
        return 0.58
    if ch.isdigit():
        return 0.50
    return 0.45


def _svg_width_lower_bound(text: str, font_size: float, font_family: str) -> tuple[float, str]:
    mono = bool(_SVG_MONO_HINT_RE.search(font_family or ""))
    em_sum = sum(_svg_char_em(ch, mono) for ch in text)
    return em_sum * font_size, ("mono-lb" if mono else "sans-lb")


def _svg_css_risk_classes(html: str) -> set[str]:
    risky: set[str] = set()
    for style_block in re.findall(r"<style\b[^>]*>(.*?)</style>", html, flags=re.DOTALL | re.IGNORECASE):
        for sel, body in re.findall(r"([^{}]+)\{([^{}]+)\}", style_block):
            if _SVG_CSS_RISK_RE.search(body):
                for cls in re.findall(r"\.([A-Za-z0-9_-]+)", sel):
                    risky.add(cls)
    return risky


class _SvgGeometryScan(HTMLParser):
    def __init__(self, risky_classes: set[str]) -> None:
        super().__init__(convert_charrefs=True)
        self.risky_classes = risky_classes
        self.svgs: list[dict[str, Any]] = []
        self.stack: list[tuple[str, dict[str, Any]]] = []
        self.text: dict[str, Any] | None = None

    def _ctx(self) -> dict[str, Any]:
        if self.stack:
            return dict(self.stack[-1][1])
        return {
            "svg": -1,
            "tx": 0.0,
            "ty": 0.0,
            "ok": True,
            "font_size": None,
            "font_family": "",
            "anchor": "start",
            "css_risk": False,
        }

    def _inherit(self, tag: str, attrs: dict[str, str]) -> dict[str, Any]:
        c = self._ctx()
        style = attrs.get("style") or ""
        fs = _svg_num(attrs.get("font-size"))
        if fs is None:
            m = _SVG_FONT_SIZE_RE.search(style)
            if m:
                fs = _svg_num(m.group(1))
        if fs is not None and fs > 0:
            c["font_size"] = fs
        ff = attrs.get("font-family")
        if not ff:
            m = _SVG_FONT_FAMILY_RE.search(style)
            if m:
                ff = m.group(1).strip()
        if ff:
            c["font_family"] = ff
        anc = attrs.get("text-anchor")
        if not anc:
            m = _SVG_ANCHOR_RE.search(style)
            if m:
                anc = m.group(1).strip().lower()
        if anc:
            c["anchor"] = anc.lower()
        tr = attrs.get("transform")
        if tr:
            mt = _SVG_TRANSLATE_RE.match(tr)
            if mt:
                c["tx"] += float(mt.group(1))
                c["ty"] += float(mt.group(2) or 0.0)
            else:
                c["ok"] = False
        cls_attr = attrs.get("class") or ""
        if any(cl in self.risky_classes for cl in cls_attr.split()):
            if "font-size" not in attrs and not _SVG_FONT_SIZE_RE.search(style):
                c["css_risk"] = True
        return c

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        self._open(tag.lower(), {k.lower(): (v or "") for k, v in attrs_list}, leaf=False)

    def handle_startendtag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        self._open(tag.lower(), {k.lower(): (v or "") for k, v in attrs_list}, leaf=True)

    def _open(self, tag: str, attrs: dict[str, str], *, leaf: bool) -> None:
        inside = bool(self.stack and self.stack[-1][1]["svg"] >= 0)
        pos = self.getpos()
        if tag == "svg":
            c = self._inherit(tag, attrs)
            vb = _svg_parse_viewbox(attrs.get("viewbox"))
            if vb is None:
                w, h = _svg_num(attrs.get("width")), _svg_num(attrs.get("height"))
                vb = [0.0, 0.0, w, h] if w and h else None
            self.svgs.append({"viewbox": vb, "rects": [], "texts": []})
            c.update(svg=len(self.svgs) - 1, tx=0.0, ty=0.0, ok=not inside)
            if not leaf:
                self.stack.append((tag, c))
            return
        if not inside:
            return
        c = self._inherit(tag, attrs)
        if tag == "rect":
            x = _svg_num(attrs.get("x", "0"))
            y = _svg_num(attrs.get("y", "0"))
            w = _svg_num(attrs.get("width"))
            h = _svg_num(attrs.get("height"))
            if c["ok"] and None not in (x, y, w, h) and w > 0 and h > 0:  # type: ignore[operator]
                self.svgs[c["svg"]]["rects"].append({
                    "x": float(x) + c["tx"], "y": float(y) + c["ty"], "w": float(w), "h": float(h),  # type: ignore[arg-type]
                })
        elif tag == "text" and self.text is None:
            xs = (attrs.get("x") or "0").split()
            ys = (attrs.get("y") or "0").split()
            self.text = {
                "svg": c["svg"], "pos": pos, "ctx": c, "attrs": attrs,
                "x": _svg_num(xs[0]) if len(xs) == 1 else None,
                "y": _svg_num(ys[0]) if len(ys) == 1 else None,
                "complex": any(k in attrs for k in ("dx", "rotate")),
                "chunks": [],
            }
        elif tag == "tspan" and self.text is not None:
            if any(k in attrs for k in ("x", "y", "dx", "dy", "rotate")) or c != self.text["ctx"]:
                self.text["complex"] = True
        if tag in _SVG_CONTAINERS and not leaf:
            self.stack.append((tag, c))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "text" and self.text is not None:
            self._finish()
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if self.text is not None and self.stack and self.stack[-1][0] in ("text", "tspan", "a"):
            self.text["chunks"].append(data)

    def _finish(self) -> None:
        t, self.text = self.text, None
        assert t is not None
        c = t["ctx"]
        content = re.sub(r"\s+", " ", "".join(t["chunks"])).strip()
        t["content"] = content
        size = c["font_size"]
        length = _svg_num(t["attrs"].get("textlength"))
        reason = (
            "frame" if not c["ok"]
            else "css_risk" if c["css_risk"]
            else "complex" if t["complex"]
            else "position" if t["x"] is None or t["y"] is None
            else "empty" if not content
            else "size" if size is None and length is None
            else "anchor" if c["anchor"] not in ("start", "middle", "end")
            else None
        )
        t["unmeasured"] = reason
        if reason is None:
            w, model = (
                (length, "textLength")
                if length is not None
                else _svg_width_lower_bound(content, float(size), c["font_family"])  # type: ignore[arg-type]
            )
            x, y = float(t["x"]) + c["tx"], float(t["y"]) + c["ty"]
            off = {"start": 0.0, "middle": -0.5, "end": -1.0}[c["anchor"]]
            t.update(
                root_x=x, root_y=y, lb_width=w, model=model, tx=c["tx"], off=off,
                lb_x0=x + off * w, lb_x1=x + (1.0 + off) * w,
            )
        self.svgs[t["svg"]]["texts"].append(t)


def _svg_enclosing_rect(rects: list[dict[str, float]], x: float, y: float) -> dict[str, float] | None:
    inside = [r for r in rects if r["x"] <= x <= r["x"] + r["w"] and r["y"] <= y <= r["y"] + r["h"]]
    return min(inside, key=lambda r: r["w"] * r["h"]) if inside else None


def check_svg_geometry(html_text: str) -> list[dict[str, str]]:
    """Deterministic lower-bound SVG geometry lint catching text box overflow and viewBox clipping."""
    scan = _SvgGeometryScan(_svg_css_risk_classes(html_text))
    scan.feed(html_text)
    scan.close()
    findings: list[dict[str, str]] = []
    for si, svg in enumerate(scan.svgs):
        vb = svg["viewbox"]
        for ti, t in enumerate(svg["texts"]):
            if t["unmeasured"] is not None:
                continue
            rect = _svg_enclosing_rect(svg["rects"], t["root_x"], t["root_y"])
            label = t.get("content", "")[:60]
            if rect and (t["lb_x0"] < rect["x"] - _SVG_EPS or t["lb_x1"] > rect["x"] + rect["w"] + _SVG_EPS):
                findings.append({
                    "code": "SVG_TEXT_OVERFLOW_BOX",
                    "detail": (
                        f"svg#{si} text#{ti} line {t['pos'][0]}: width>={t['lb_width']:.1f} "
                        f"({t['model']}) vs rect x={rect['x']:g} w={rect['w']:g}: {label!r}"
                    ),
                })
            if vb and (t["lb_x0"] < vb[0] - _SVG_EPS or t["lb_x1"] > vb[0] + vb[2] + _SVG_EPS):
                findings.append({
                    "code": "SVG_TEXT_VIEWBOX_CLIP",
                    "detail": (
                        f"svg#{si} text#{ti} line {t['pos'][0]}: [{t['lb_x0']:.1f},{t['lb_x1']:.1f}] "
                        f"outside viewBox [{vb[0]:g},{vb[0] + vb[2]:g}]"
                    ),
                })
    return findings

def lint_html(html_text: str, audience: str = "shareable") -> list[dict[str, str]]:
    """Default-deny static allowlist linter for silent offline visual briefs."""
    findings: list[dict[str, str]] = []
    parser = _TagCollector()
    parser.feed(html_text)
    disallowed = sorted(parser.tags - ALLOWED_HTML_TAGS)
    if disallowed:
        findings.append({"code": "DISALLOWED_HTML_TAG", "detail": f"tags outside visual allowlist: {disallowed}"})
    if LINT_EXTERNAL_ASSET_RE.search(html_text):
        findings.append({"code": "EXTERNAL_NETWORK_ASSET", "detail": "Offline HTML must not reference http(s) assets"})
    if 'id="rail-current"' not in html_text or 'id="rail-limit"' not in html_text:
        findings.append({"code": "RECOVERY_RAIL_MISSING", "detail": "Attention-recovery rail fields missing"})
    if 'role="tablist"' not in html_text or 'role="tabpanel"' not in html_text:
        findings.append({"code": "ARIA_TABS_MISSING", "detail": "Accessible tablist/tabpanel markup missing"})
    if "stroke:var(--line)" in html_text or 'stroke="var(--line)"' in html_text:
        findings.append({"code": "SVG_STROKE_FLOOR_VIOLATION", "detail": "SVG stroke must be >= #4A4A4A, never var(--line)"})
    findings.extend(check_svg_geometry(html_text))
    _ = audience
    return findings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos-artifact-render", description="Canonical standalone visual brief CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("contract", help="Print schema contract and config precedence")

    p_build = sub.add_parser("build", help="Render standalone offline HTML from config.json + input.json + --set")
    p_build.add_argument("--config", type=Path, default=REPO_DEFAULT_CONFIG)
    p_build.add_argument("--input", dest="input_path", type=Path, required=True)
    p_build.add_argument("--set", dest="overrides", action="append", default=[])
    p_build.add_argument("--out", type=Path, default=None)

    p_lint = sub.add_parser("lint", help="Run static allowlist, offline, and accessibility lint")
    p_lint.add_argument("--file", type=Path, required=True)
    p_lint.add_argument("--audience", choices=("shareable", "internal"), default="shareable")
    p_lint.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "contract":
            _, locked, sha = load_config(REPO_DEFAULT_CONFIG)
            print(json.dumps({
                "ok": True,
                "schema_version": SCHEMA_VERSION,
                "template": TEMPLATE_ID,
                "silent_visual_only": True,
                "precedence": ["config.json", "input.json", "--set dotted.key=value"],
                "security_locked_keys": sorted(locked),
                "default_config_sha256": sha,
            }, indent=2, ensure_ascii=False))
            return 0

        if args.cmd == "build":
            model = load_effective_model(args.config, args.input_path, args.overrides)
            html = render_html(model)
            findings = lint_html(html, audience=model["page"]["audience"])
            if findings:
                raise ArtifactError("SELF_LINT_FAILED", json.dumps(findings, ensure_ascii=False))
            raw = html.encode("utf-8")
            sha = "sha256:" + hashlib.sha256(raw).hexdigest()
            if args.out is not None:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_bytes(raw)
                print(json.dumps({
                    "ok": True,
                    "out": str(args.out),
                    "bytes": len(raw),
                    "sha256": sha,
                    "tabs": len(model["tabs"]),
                    "silent_visual_only": True,
                    "lint": "CLEAN",
                }, indent=2, ensure_ascii=False))
            else:
                sys.stdout.write(html)
            return 0

        if args.cmd == "lint":
            _require(args.file.is_file(), "FILE_ABSENT", str(args.file))
            html = args.file.read_text(encoding="utf-8")
            findings = lint_html(html, audience=args.audience)
            result = {"ok": not findings, "status": "CLEAN" if not findings else "VIOLATIONS",
                      "file": str(args.file), "findings": findings}
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(result["status"])
            return 0 if not findings else 2
    except ArtifactError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
