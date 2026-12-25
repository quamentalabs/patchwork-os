# SPDX-License-Identifier: Apache-2.0
"""Clean-room canonical CLI & interactive HTML5 drag-and-drop Cockpit template generator.

Defaults to the canonical 5-zone Cockpit spatial architecture:
  1. `top_hud`         -- Full-width top telemetry & hot-context HUD bar
  2. `left_rail`       -- 270px Explorer, verification rules, and Memory/Alerts dock
  3. `center_canvas`   -- Dominant 1fr orbital Star-Map graph + NOW-Ring node inspector
  4. `right_workbench` -- 395px stacked Sessions, 5-Runtime x Model x Effort Launcher,
                          Embedded Vanilla-UI PTY/WSL Terminal, and Live Sessions roster
  5. `bottom_quarry`   -- Full-width expandable Quarry ROI Decision Drawer & custom bar

Operators can drag-and-drop (or keyboard-move via `Move Zone`) any grouped feature tile
across zones, toggle collapse/expand, reset to the canonical 5-zone default, and export
canonical JSON. Follows Patchwork-OS 3-layer locked config precedence:
`config-json < input-json < --set`. Zero external network assets, zero innerHTML.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config

EXPECTED_KIND = "pwos-template-generator-config"


class TemplateGeneratorError(ValueError):
    """Fail-closed validation refusal for template generator configs and layouts."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_config(
    config_json: str | Path | Mapping[str, Any] | None,
    input_json: str | Path | Mapping[str, Any] | None = None,
    set_pairs: Sequence[str] | None = None,
) -> Dict[str, Any]:
    if config_json is None:
        raise TemplateGeneratorError("CONFIG_REQUIRED", "--config-json is mandatory")
    cfg = resolve_locked_config(
        config_json,
        input_json,
        set_pairs,
        expected_kind=EXPECTED_KIND,
        allow_new_top_keys=(),
    )
    locked = set(cfg.get("security_locked_keys") or [])
    for key in ("allowed_zones", "forbid_external_network_assets", "authority"):
        if key not in locked:
            raise TemplateGeneratorError("LOCKED_KEY_MISSING", key)
    if cfg.get("forbid_external_network_assets") is not True:
        raise TemplateGeneratorError("EXTERNAL_ASSETS_MUST_BE_FORBIDDEN", "must be true")
    zones = cfg.get("allowed_zones") or []
    if not isinstance(zones, list) or not zones:
        raise TemplateGeneratorError("ALLOWED_ZONES_EMPTY", "allowed_zones required")
    return cfg


def validate_layout(cfg: Mapping[str, Any], layout: Mapping[str, Any]) -> Dict[str, Any]:
    allowed_zones = set(cfg.get("allowed_zones") or [])
    groups = layout.get("feature_groups")
    if not isinstance(groups, list) or not groups:
        raise TemplateGeneratorError("LAYOUT_GROUPS_EMPTY", "feature_groups required")
    seen_ids = set()
    normalized: List[Dict[str, Any]] = []
    for g in groups:
        if not isinstance(g, Mapping):
            raise TemplateGeneratorError("LAYOUT_GROUP_NOT_OBJECT", "group must be mapping")
        gid = str(g.get("id") or "").strip()
        zone = str(g.get("zone") or "").strip()
        if not gid or gid in seen_ids:
            raise TemplateGeneratorError("LAYOUT_GROUP_ID_INVALID_OR_DUPLICATE", repr(gid))
        if zone not in allowed_zones:
            raise TemplateGeneratorError("LAYOUT_ZONE_INVALID", f"{zone!r} not in {sorted(allowed_zones)}")
        seen_ids.add(gid)
        normalized.append(
            {
                "id": gid,
                "title": str(g.get("title") or gid),
                "zone": zone,
                "order": int(g.get("order", len(normalized) + 1)),
                "collapsible": bool(g.get("collapsible", True)),
                "default_expanded": bool(g.get("default_expanded", True)),
                "badge": str(g.get("badge") or "Module"),
                "description": str(g.get("description") or ""),
                "preview_kind": str(g.get("preview_kind") or "generic_svg"),
            }
        )
    canonical = json.dumps(normalized, sort_keys=True, ensure_ascii=False)
    return {
        "ok": True,
        "group_count": len(normalized),
        "zones_used": sorted({g["zone"] for g in normalized}),
        "layout_sha256": _sha256_text(canonical),
        "feature_groups": normalized,
    }


def preview_svg_for(kind: str) -> str:
    if kind == "radar_svg" or kind == "quarry_drawer_interactive":
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 110" width="220" height="110" role="img" aria-label="ROI radar preview">'
            '<polygon points="110,12 162,42 146,96 74,96 58,42" fill="none" stroke="#384654"/>'
            '<polygon points="110,22 152,46 138,88 82,86 68,46" fill="rgba(108,197,220,0.28)" stroke="#6CC5DC" stroke-width="2"/>'
            '<text x="110" y="10" text-anchor="middle" fill="#9AA7B4" font-size="9">Short ROI</text>'
            '<text x="172" y="46" fill="#9AA7B4" font-size="9">Long ROI</text>'
            '<text x="150" y="106" fill="#9AA7B4" font-size="9">Risk</text>'
            '<text x="42" y="106" fill="#9AA7B4" font-size="9">Coverage</text>'
            '<text x="28" y="46" fill="#9AA7B4" font-size="9">Agility</text>'
            '</svg>'
        )
    if kind == "alerts_svg":
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 230 88" width="230" height="88" role="img" aria-label="Memory and alerts preview">'
            '<rect x="4" y="6" width="222" height="22" rx="4" fill="#13222D" stroke="#4FBF8B"/>'
            '<text x="12" y="21" fill="#7CC98B" font-size="9.5">OK: 4-Way SSoT Parity Verified</text>'
            '<rect x="4" y="34" width="222" height="22" rx="4" fill="#261D12" stroke="#F5A65B"/>'
            '<text x="12" y="49" fill="#F5A65B" font-size="9.5">QUARRY: 1 Unresolved Decision Card</text>'
            '<rect x="4" y="62" width="222" height="20" rx="4" fill="#101821" stroke="#384654"/>'
            '<text x="12" y="75" fill="#9AA7B4" font-size="9">Pointer: resume-brief.json (body-free)</text>'
            '</svg>'
        )
    if kind in ("graph_svg", "starmap_interactive"):
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340" width="100%" height="320" role="img" aria-label="Orbital Star-Map Knowledge Graph">'
            '<defs>'
            '<radialGradient id="bgGlow" cx="50%" cy="50%" r="55%">'
            '<stop offset="0%" stop-color="#143248" stop-opacity="0.55"/>'
            '<stop offset="100%" stop-color="#070C12" stop-opacity="0.98"/>'
            '</radialGradient>'
            '</defs>'
            '<rect x="0" y="0" width="640" height="340" rx="8" fill="url(#bgGlow)" stroke="#1E3042"/>'
            '<ellipse cx="320" cy="175" rx="255" ry="128" fill="none" stroke="#1E3346" stroke-dasharray="3 4"/>'
            '<ellipse cx="320" cy="175" rx="185" ry="92" fill="none" stroke="#244058"/>'
            '<ellipse cx="320" cy="175" rx="110" ry="54" fill="none" stroke="#2E6F7E" stroke-width="1.4"/>'
            '<line x1="320" y1="175" x2="155" y2="82" stroke="#4D89A8" stroke-width="1.2" opacity="0.75"/>'
            '<line x1="320" y1="175" x2="485" y2="90" stroke="#4FBF8B" stroke-width="1.2" opacity="0.75"/>'
            '<line x1="320" y1="175" x2="145" y2="258" stroke="#D96B98" stroke-width="1.2" opacity="0.75"/>'
            '<line x1="320" y1="175" x2="495" y2="256" stroke="#F5A65B" stroke-width="1.2" opacity="0.75"/>'
            '<line x1="320" y1="175" x2="320" y2="48" stroke="#6CC5DC" stroke-width="1.2" opacity="0.8"/>'
            '<line x1="320" y1="175" x2="320" y2="296" stroke="#7CC98B" stroke-width="1.2" opacity="0.8"/>'
            '<g class="demo-node" data-node-id="polaris-hub" tabindex="0">'
            '<circle cx="320" cy="175" r="24" fill="#1C3D52" stroke="#F5B841" stroke-width="2.5"/>'
            '<rect x="234" y="198" width="172" height="20" rx="4" fill="#F5B841"/>'
            '<text x="320" y="211" text-anchor="middle" fill="#0B1016" font-size="10" font-weight="700">POLARIS: Hot Context Hub</text>'
            '</g>'
            '<g class="demo-node" data-node-id="hub-ssot" tabindex="0">'
            '<circle cx="155" cy="82" r="10" fill="#6CC5DC" stroke="#E6EDF3" stroke-width="1.5"/>'
            '<rect x="86" y="54" width="138" height="18" rx="4" fill="#0E1822" stroke="#365068"/>'
            '<text x="155" y="66" text-anchor="middle" fill="#E6EDF3" font-size="9.5">Memory Architecture</text>'
            '</g>'
            '<g class="demo-node" data-node-id="guard-gate" tabindex="0">'
            '<circle cx="320" cy="48" r="9" fill="#4FBF8B" stroke="#E6EDF3" stroke-width="1.5"/>'
            '<rect x="242" y="20" width="156" height="18" rx="4" fill="#0E1822" stroke="#365068"/>'
            '<text x="320" y="32" text-anchor="middle" fill="#E6EDF3" font-size="9.5">Harness Escalation Ladder</text>'
            '</g>'
            '<g class="demo-node" data-node-id="roi-engine" tabindex="0">'
            '<circle cx="485" cy="90" r="10" fill="#F5A65B" stroke="#E6EDF3" stroke-width="1.5"/>'
            '<rect x="424" y="62" width="122" height="18" rx="4" fill="#0E1822" stroke="#365068"/>'
            '<text x="485" y="74" text-anchor="middle" fill="#E6EDF3" font-size="9.5">5-Axis Quarry ROI</text>'
            '</g>'
            '<g class="demo-node" data-node-id="vla-seat" tabindex="0">'
            '<circle cx="145" cy="258" r="10" fill="#D96B98" stroke="#E6EDF3" stroke-width="1.5"/>'
            '<rect x="64" y="274" width="162" height="18" rx="4" fill="#0E1822" stroke="#365068"/>'
            '<text x="145" y="286" text-anchor="middle" fill="#E6EDF3" font-size="9.5">Session Continuity &amp; PTY</text>'
            '</g>'
            '<g class="demo-node" data-node-id="inter-cli" tabindex="0">'
            '<circle cx="495" cy="256" r="10" fill="#7CC98B" stroke="#E6EDF3" stroke-width="1.5"/>'
            '<rect x="418" y="272" width="154" height="18" rx="4" fill="#0E1822" stroke="#365068"/>'
            '<text x="495" y="284" text-anchor="middle" fill="#E6EDF3" font-size="9.5">Inter-CLI Supervision</text>'
            '</g>'
            '<g class="demo-node" data-node-id="req-ledger" tabindex="0">'
            '<circle cx="320" cy="296" r="9" fill="#6CC5DC" stroke="#E6EDF3" stroke-width="1.5"/>'
            '<rect x="244" y="312" width="152" height="18" rx="4" fill="#0E1822" stroke="#365068"/>'
            '<text x="320" y="324" text-anchor="middle" fill="#E6EDF3" font-size="9.5">Requirements Ledger</text>'
            '</g>'
            '</svg>'
        )
    if kind == "bus_svg":
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 56" width="420" height="56" role="img" aria-label="Pull-only mailbox ledger">'
            '<rect x="4" y="6" width="412" height="44" rx="5" fill="#0B1118" stroke="#2C3E50"/>'
            '<text x="14" y="24" fill="#6CC5DC" font-size="10">PULL-ONLY MAILBOX: seq=58 -&gt; seq=59 (sha256 verified, zero unsolicited pushes)</text>'
            '<text x="14" y="40" fill="#9AA7B4" font-size="9">Cross-seat handoff ledger: observer=RO | reap_orphans=0 | audit=append-only</text>'
            '</svg>'
        )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 70" width="220" height="70" role="img" aria-label="Module preview">'
        '<rect x="6" y="8" width="208" height="54" rx="6" fill="#101821" stroke="#384654"/>'
        '<text x="18" y="32" fill="#6CC5DC" font-size="10">Modular Patchwork-OS Tile</text>'
        '<text x="18" y="48" fill="#9AA7B4" font-size="9">Drag handle or click Move Zone</text>'
        '</svg>'
    )


def render_html(cfg: Mapping[str, Any], layout: Mapping[str, Any]) -> str:
    validated = validate_layout(cfg, layout)
    title = html.escape(str(cfg.get("default_title") or "Patchwork-OS Cockpit v2 · Canonical 5-Zone Layout Studio"))
    zones = list(cfg["allowed_zones"])
    catalog = cfg.get("runtime_launch_catalog") or {
        "families": ["codex", "muse", "agy", "claude", "kiro"],
        "models_by_family": {
            "codex": ["model-frontier-tier", "model-mini-tier"],
            "muse": ["model-wonder-tier", "model-lite-tier"],
            "agy": ["model-pro-tier", "model-flash-tier"],
            "claude": ["model-opus-tier", "model-sonnet-tier"],
            "kiro": ["model-reasoning-tier", "model-fast-tier"],
        },
        "efforts": ["xhigh", "high", "medium", "low"],
        "transports": ["zero-cdn-ansi-pty", "wsl-pty-bridge", "win-conpty", "native-posix-pty", "local-xterm-js"],
        "workspaces": ["worktree (NAS CoW)", "work-ro (SSoT RO)", "home"],
        "permissions": ["standard (safe)", "workspace-auto", "bypass (yolo)"],
    }
    payload = {
        "schema_version": 1,
        "kind": "pwos-cockpit-layout-state",
        "layout_preset": str(cfg.get("default_layout_preset") or "cockpit_5zone_canonical"),
        "allowed_zones": zones,
        "layout_sha256": validated["layout_sha256"],
        "feature_groups": validated["feature_groups"],
        "runtime_launch_catalog": catalog,
        "node_details": {
            "polaris-hub": {
                "title": "POLARIS: Hot Context Hub",
                "ring": "POLARIS",
                "category": "North Star",
                "degree": 18,
                "path": "vault/hot-context/polaris.md",
                "tags": ["#polaris", "#now", "#active", "#ssot"],
                "ports": ["pointer-only-brief", "4-way-sync", "quarry-binding"],
                "status": "ok",
                "note": "Primary pointer-only context hub anchoring active cross-runtime sessions.",
            },
            "guard-gate": {
                "title": "Harness Escalation Ladder",
                "ring": "NOW RING",
                "category": "System Core",
                "degree": 5,
                "path": "docs/references/harness-escalation-ladder.md",
                "tags": ["#now", "#map", "#governance", "#hooks"],
                "ports": ["pre-tool-use", "z10-lint", "fail-open-rca-guard"],
                "status": "ok",
                "note": "Every rule is written after empirical failure evidence and enforced at deterministic hook layers.",
            },
            "hub-ssot": {
                "title": "Memory Architecture",
                "ring": "NOW RING",
                "category": "Canonical SSoT",
                "degree": 12,
                "path": "config/control/runtime-registry.json",
                "tags": ["#ssot", "#config-json", "#hash-ledger"],
                "ports": ["config-json", "input-json", "hash-ledger"],
                "status": "verified",
                "note": "3-layer locked config resolution (config-json < input-json < --set) with zero hardcoding.",
            },
            "roi-engine": {
                "title": "5-Axis Quarry ROI",
                "ring": "NEXT RING",
                "category": "Decision Engine",
                "degree": 9,
                "path": "scripts/control/quarry_decision.py",
                "tags": ["#quarry", "#roi", "#append-only"],
                "ports": ["radar-svg", "expand-collapse", "decision-receipt"],
                "status": "verified",
                "note": "Weighted 5-axis scoring across independent and synergetic hybrid options.",
            },
            "vla-seat": {
                "title": "Session Continuity & PTY",
                "ring": "NOW RING",
                "category": "Execution Plane",
                "degree": 7,
                "path": "src/patchwork_os/native_interactive_launcher.py",
                "tags": ["#pty", "#wt-interactive", "#orphan-zero"],
                "ports": ["zero-cdn-ansi-pty", "wsl-pty-bridge", "orphan-zero-reap"],
                "status": "active",
                "note": "Embedded vanilla-UI PTY/WSL console and native interactive launcher with birth-token reaping.",
            },
            "inter-cli": {
                "title": "Inter-CLI Supervision",
                "ring": "NEXT RING",
                "category": "Cross-Family Panel",
                "degree": 6,
                "path": "config/control/deploy-v3.config.json",
                "tags": ["#xfam", "#xrun", "#triad"],
                "ports": ["composer", "validator", "synthesizer"],
                "status": "active",
                "note": "Distinct family assignment (composer != validator != synthesizer) across 5 runtimes.",
            },
            "req-ledger": {
                "title": "Requirements Ledger",
                "ring": "NOW RING",
                "category": "Governance",
                "degree": 11,
                "path": "docs/references/requirements-ledger.md",
                "tags": ["#requirements", "#frr", "#audit"],
                "ports": ["frr-check", "closure-receipt"],
                "status": "ok",
                "note": "Immutable requirement-to-evidence binding ledger.",
            },
        },
        "quarry_options": [
            {"id": "OPT1_CANONICAL_5ZONE", "tier": "S-TIER", "score": 95.4, "stars": 5, "label": "[Recommended] Canonical 5-Zone Layout (Explorer + Star-Map + Right PTY + Bottom Quarry)"},
            {"id": "OPT2_WIDE_CANVAS", "tier": "S-TIER", "score": 91.2, "stars": 5, "label": "Wide Star-Map Focus (Collapse Left Explorer, Keep Right PTY + Bottom Quarry)"},
            {"id": "OPT3_TERMINAL_FIRST", "tier": "A-TIER", "score": 88.6, "stars": 4, "label": "Multi-Seat PTY Workbench (Promote Embedded PTY & Launch to Center Canvas)"},
            {"id": "OPT4_AUDIT_DOCK", "tier": "A-TIER", "score": 86.1, "stars": 4, "label": "Governance & Mailbox First (Keep Hash-Chained Ledger Expanded in Bottom Dock)"},
        ],
    }
    svg_map = {g["id"]: preview_svg_for(g["preview_kind"]) for g in validated["feature_groups"]}
    payload_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    svg_json = json.dumps(svg_map, ensure_ascii=False).replace("</", "<\\/")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{
  --bg:#060B11; --panel:#0B121B; --card:#101A26; --card2:#142130;
  --ink:#E6EDF3; --muted:#8FA1B3; --accent:#5BC4E2; --gold:#F5B841;
  --ok:#4FBF8B; --warn:#F5A65B; --bad:#E96A6A; --edge:#1F3042;
}}
* {{ box-sizing:border-box; }}
body {{ margin:0; font:12.5px/1.4 system-ui, -apple-system, sans-serif; background:var(--bg); color:var(--ink); }}
header.studio-bar {{
  display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:8px;
  padding:7px 14px; border-bottom:1px solid var(--edge); background:#080E16;
}}
.brand {{ display:flex; align-items:center; gap:8px; font-weight:700; letter-spacing:.05em; font-size:13px; }}
.pill-live {{ padding:2px 7px; border-radius:4px; background:#123326; color:var(--ok); border:1px solid #2A6A4E; font-size:10.5px; font-weight:700; }}
.pill-mode {{ padding:2px 7px; border-radius:4px; background:#142230; color:var(--accent); border:1px solid #27445C; font-size:10.5px; }}
.toolbar {{ display:flex; gap:6px; flex-wrap:wrap; align-items:center; }}
button {{ background:#0E1824; color:var(--ink); border:1px solid #2F4D66; border-radius:5px; padding:4px 9px; cursor:pointer; font-size:11.5px; }}
button:hover {{ background:#16283B; border-color:var(--accent); }}
button:disabled {{ opacity:.4; cursor:not-allowed; }}
button.danger {{ border-color:#8A3339; color:#FF8E8E; background:#241114; }}
button.ok {{ border-color:#2F7D5B; color:#7CE2AE; background:#0F261D; }}
button.gold {{ border-color:#A87B24; color:#0B1016; background:var(--gold); font-weight:700; }}
select, input {{ background:#070D14; color:var(--ink); border:1px solid #263A4D; border-radius:4px; padding:4px 7px; font-size:11.5px; }}

/* Canonical 5-Zone Cockpit Grid matching live augi-cmd (:41234) proportions */
main.cockpit-grid {{
  display:grid;
  grid-template-columns: 270px minmax(440px, 1fr) 395px;
  gap:8px;
  padding:8px 10px;
  align-items:start;
}}
@media (max-width: 1180px) {{
  main.cockpit-grid {{ grid-template-columns: 1fr; }}
  .zone[data-zone="top_hud"], .zone[data-zone="bottom_quarry"] {{ grid-column: auto !important; }}
}}
.zone {{
  background:var(--panel); border:1px dashed #213447; border-radius:8px;
  padding:7px; min-height:72px; transition:border-color .15s, background .15s;
}}
.zone[data-zone="top_hud"] {{ grid-column: 1 / -1; min-height:54px; }}
.zone[data-zone="bottom_quarry"] {{ grid-column: 1 / -1; min-height:110px; }}
.zone[data-zone="left_rail"], .zone[data-zone="center_canvas"], .zone[data-zone="right_workbench"] {{ min-height: 430px; }}
.zone.drag-over {{ border-color:var(--accent); background:#102232; }}
.zone-head {{
  display:flex; justify-content:space-between; align-items:center; margin-bottom:6px;
  font-size:10px; text-transform:uppercase; letter-spacing:.08em; color:var(--muted);
}}
.tile {{
  background:var(--card); border:1px solid var(--edge); border-radius:7px;
  padding:8px 9px; margin-bottom:8px; cursor:grab;
}}
.tile:last-child {{ margin-bottom:0; }}
.tile.dragging {{ opacity:.45; border-color:var(--accent); }}
.tile-head {{ display:flex; justify-content:space-between; align-items:center; gap:6px; flex-wrap:wrap; }}
.tile-title {{ font-weight:700; font-size:12px; color:var(--ink); }}
.badge {{ padding:1px 6px; border:1px solid #2A4359; border-radius:999px; font-size:10px; color:var(--accent); background:#0B1622; }}
.tile-body {{ margin-top:7px; color:var(--muted); font-size:11.5px; }}
.tile[data-collapsed="1"] .tile-body {{ display:none; }}

/* HUD strip */
.hud-metrics {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:10px; padding:4px 6px; background:#081018; border:1px solid #1C2E40; border-radius:6px; }}
.hud-banner {{ color:var(--ink); font-weight:600; font-size:12px; }}
.hud-kpis {{ display:flex; gap:14px; flex-wrap:wrap; }}
.hud-kpi {{ display:flex; flex-direction:column; align-items:flex-end; }}
.hud-kpi .k {{ font-size:9px; color:var(--muted); letter-spacing:.06em; }}
.hud-kpi .v {{ font-size:13px; font-weight:700; color:var(--ink); }}

/* Explorer left rail */
.explorer-meta {{ font-family:ui-monospace, Consolas, monospace; font-size:10.5px; color:#A8BBCF; background:#080F17; border:1px solid #1B2C3D; border-radius:5px; padding:6px 8px; margin-bottom:7px; }}
.rule-list {{ list-style:none; margin:6px 0 0; padding:0; max-height:175px; overflow:auto; font-size:10.5px; }}
.rule-list li {{ display:flex; gap:6px; padding:3px 4px; border-bottom:1px solid #152332; }}
.rule-id {{ color:var(--accent); font-family:ui-monospace, Consolas, monospace; min-width:26px; }}

/* Center Star-Map + docked inspector */
.starmap-wrap {{ display:grid; grid-template-columns: minmax(260px, 1fr) 215px; gap:8px; align-items:stretch; }}
@media (max-width: 1420px) {{ .starmap-wrap {{ grid-template-columns: 1fr; }} }}
.inspector-dock {{ background:#09111A; border:1px solid #243A4E; border-radius:6px; padding:8px; display:flex; flex-direction:column; gap:6px; }}
.inspector-ring {{ font-size:10px; color:var(--gold); letter-spacing:.06em; font-weight:700; }}
.inspector-title {{ font-size:12.5px; font-weight:700; color:var(--ink); }}
.tag-row {{ display:flex; flex-wrap:wrap; gap:4px; }}
.tag-chip {{ padding:1px 5px; border-radius:4px; background:#122232; color:#8AD1E8; font-size:10px; }}
.legend-bar {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:7px; padding-top:6px; border-top:1px solid #192A3B; font-size:10.5px; color:var(--muted); }}
.demo-node {{ cursor:pointer; }}
.demo-node:hover circle {{ stroke:#FFFFFF; stroke-width:2.5; }}

/* Right workbench: Launcher + PTY + Roster */
.launcher-row {{ display:flex; flex-wrap:wrap; gap:5px; align-items:center; margin-bottom:6px; }}
.launcher-row label {{ display:inline-flex; align-items:center; gap:4px; font-size:10.5px; color:var(--muted); }}
.seat-tab-bar {{ display:flex; flex-wrap:wrap; gap:5px; margin-bottom:6px; }}
.seat-pill {{ display:inline-flex; align-items:center; gap:5px; padding:2px 7px; border:1px solid #294156; border-radius:999px; font-size:10.5px; background:#0B141E; color:var(--ink); cursor:pointer; }}
.seat-pill.active {{ border-color:var(--accent); color:var(--accent); background:#122536; }}
.pty-screen {{ margin:0; padding:7px; background:#05090E; border:1px solid #1F3244; border-radius:5px; color:#7CE2AE; font:11px/1.38 ui-monospace, Consolas, monospace; min-height:110px; max-height:165px; overflow:auto; white-space:pre-wrap; }}
.pty-input-row {{ display:flex; gap:5px; margin-top:6px; }}
.pty-input-row input {{ flex:1; }}
.roster-list {{ margin-top:7px; border-top:1px solid #1B2C3D; padding-top:6px; display:flex; flex-direction:column; gap:4px; }}
.roster-row {{ display:flex; justify-content:space-between; align-items:center; font-size:10.5px; padding:3px 6px; background:#0A131C; border:1px solid #1A2B3C; border-radius:4px; }}

/* Bottom Quarry Decision Drawer */
.quarry-top {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:8px; margin-bottom:7px; }}
.quarry-cards {{ display:grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap:7px; margin-top:7px; }}
.q-card {{ background:#0B141E; border:1px solid #264057; border-radius:6px; padding:7px 9px; display:flex; flex-direction:column; gap:5px; }}
.q-card.selected {{ border-color:var(--gold); box-shadow:0 0 0 1px rgba(245,184,65,0.35); }}
.q-tier {{ font-size:10px; font-weight:700; color:var(--accent); }}
.q-score {{ font-size:12px; font-weight:700; color:var(--gold); }}
.quarry-custom {{ display:flex; gap:6px; margin-top:8px; }}
.quarry-custom input {{ flex:1; }}
.quarry-radar-panel {{ margin-top:7px; padding:7px; background:#081018; border:1px solid #1F3244; border-radius:6px; display:flex; align-items:center; gap:14px; flex-wrap:wrap; }}
.quarry-radar-panel[hidden] {{ display:none; }}

.preview-box {{ margin-top:6px; padding:6px; background:#080F17; border:1px solid #1C2E40; border-radius:6px; overflow:auto; }}
details.export-drawer {{ margin:6px 10px 14px; background:var(--panel); border:1px solid var(--edge); border-radius:7px; padding:6px 10px; }}
details.export-drawer summary {{ cursor:pointer; font-size:11.5px; color:var(--accent); font-weight:600; }}
pre#export-json {{ margin:8px 0 0; padding:10px; background:#05090E; border:1px solid var(--edge); border-radius:6px; color:var(--ok); font-size:11px; overflow:auto; max-height:220px; }}
dialog#node-detail-modal {{ background:var(--panel); color:var(--ink); border:1px solid var(--accent); border-radius:8px; max-width:460px; width:92%; padding:16px; }}
dialog::backdrop {{ background:rgba(0,0,0,0.68); }}
</style>
</head>
<body>
<header class="studio-bar">
  <div class="brand">
    <span>PATCHWORK COCKPIT</span>
    <span class="pill-mode">V2 · OBSERVER</span>
    <span class="pill-live">live</span>
    <span style="color:var(--muted);font-weight:400;font-size:11.5px;">Canonical 5-Zone Default (Drag-and-Drop Modular Studio)</span>
  </div>
  <div class="toolbar">
    <button type="button" id="btn-expand-all">Expand All</button>
    <button type="button" id="btn-collapse-all">Collapse All</button>
    <button type="button" id="btn-reset">Reset Default (5-Zone)</button>
    <button type="button" id="btn-export">Export Layout JSON</button>
  </div>
</header>

<main class="cockpit-grid" id="layout-grid"></main>

<details class="export-drawer">
  <summary>Canonical Exported Layout JSON (Click to Inspect)</summary>
  <pre id="export-json" aria-label="Exported layout JSON"></pre>
</details>

<dialog id="node-detail-modal" aria-label="Node detail popup">
  <h3 id="modal-title" style="margin:0 0 8px;">Node Detail</h3>
  <p id="modal-meta" style="color:var(--muted);font-size:12px;"></p>
  <ul id="modal-ports" style="font-size:12px;"></ul>
  <div style="text-align:right;margin-top:12px;"><button type="button" id="modal-close">Close</button></div>
</dialog>

<script type="application/json" id="layout-data">{payload_json}</script>
<script type="application/json" id="preview-svgs">{svg_json}</script>
<script>
(function () {{
  "use strict";
  var initial = JSON.parse(document.getElementById("layout-data").textContent);
  var svgs = JSON.parse(document.getElementById("preview-svgs").textContent);
  var catalog = initial.runtime_launch_catalog || {{}};
  var groups = JSON.parse(JSON.stringify(initial.feature_groups));
  var collapsed = {{}};
  groups.forEach(function (g) {{ collapsed[g.id] = !g.default_expanded; }});
  var dragId = null;
  var selectedNodeId = "guard-gate";
  var selectedQuarryId = (initial.quarry_options && initial.quarry_options[0] && initial.quarry_options[0].id) || "OPT1_CANONICAL_5ZONE";
  var quarryRadarExpanded = false;
  var quarryLog = [];

  var launcherState = {{
    family: (catalog.families && catalog.families[0]) || "codex",
    model: "",
    effort: (catalog.efforts && catalog.efforts[0]) || "xhigh",
    transport: (catalog.transports && catalog.transports[0]) || "zero-cdn-ansi-pty",
    workspace: (catalog.workspaces && catalog.workspaces[0]) || "worktree (NAS CoW)",
    permission: (catalog.permissions && catalog.permissions[0]) || "standard (safe)",
    seq: 2,
    activeSeatId: "seat-codex-1",
    seats: [
      {{
        id: "seat-codex-1",
        family: "codex",
        model: "model-frontier-tier",
        effort: "xhigh",
        transport: "zero-cdn-ansi-pty",
        workspace: "worktree (NAS CoW)",
        permission: "workspace-auto",
        birth: "birth:seat-codex-1:init",
        status: "running",
        readOnly: true,
        lines: [
          "[SEAT] seat-codex-1 family=codex effort=xhigh transport=zero-cdn-ansi-pty",
          "[LEASE] mode=READ_ONLY (observer safe; click Take Control to send input)"
        ]
      }},
      {{
        id: "seat-claude-2",
        family: "claude",
        model: "model-opus-tier",
        effort: "high",
        transport: "wsl-pty-bridge",
        workspace: "work-ro (SSoT RO)",
        permission: "standard (safe)",
        birth: "birth:seat-claude-2:init",
        status: "running",
        readOnly: true,
        lines: [
          "[SEAT] seat-claude-2 family=claude effort=high transport=wsl-pty-bridge",
          "[LEASE] mode=READ_ONLY (birth token verified; orphan_count=0)"
        ]
      }}
    ]
  }};

  function defaultModelFor(fam) {{
    var list = (catalog.models_by_family || {{}})[fam] || ["model-default"];
    return list[0];
  }}
  launcherState.model = defaultModelFor(launcherState.family);

  function openNodeModal(nodeId) {{
    selectedNodeId = nodeId;
    var info = (initial.node_details || {{}})[nodeId] || {{ title: nodeId, ports: ["inspect"], status: "unknown", note: "" }};
    document.getElementById("modal-title").textContent = info.title + " (" + nodeId + ")";
    document.getElementById("modal-meta").textContent = "Ring: " + (info.ring || "NOW") + " | Category: " + (info.category || "Node") + " | Status: " + info.status + " — " + (info.note || "");
    var ul = document.getElementById("modal-ports");
    ul.textContent = "";
    (info.ports || []).forEach(function (p) {{
      var li = document.createElement("li");
      li.textContent = p;
      ul.appendChild(li);
    }});
    var dlg = document.getElementById("node-detail-modal");
    if (typeof dlg.showModal === "function") {{ dlg.showModal(); }} else {{ dlg.setAttribute("open", "open"); }}
    render();
  }}

  function exportJson() {{
    var out = {{
      schema_version: 1,
      kind: "pwos-cockpit-layout-export",
      layout_preset: initial.layout_preset || "cockpit_5zone_canonical",
      feature_groups: groups.map(function (g, idx) {{
        return {{ id: g.id, zone: g.zone, order: idx + 1, default_expanded: !collapsed[g.id] }};
      }}),
      runtime_launch_defaults: {{
        family: launcherState.family,
        model: launcherState.model,
        effort: launcherState.effort,
        transport: launcherState.transport,
        workspace: launcherState.workspace,
        permission: launcherState.permission,
        active_seats: launcherState.seats.filter(function (s) {{ return s.status !== "reaped"; }}).length
      }},
      selected_quarry_option: selectedQuarryId
    }};
    document.getElementById("export-json").textContent = JSON.stringify(out, null, 2);
    return out;
  }}

  function cycleZone(groupId) {{
    var zones = initial.allowed_zones || [];
    if (!zones.length) return;
    groups.forEach(function (g) {{
      if (g.id === groupId) {{
        var idx = zones.indexOf(g.zone);
        g.zone = zones[(idx + 1) % zones.length];
      }}
    }});
    render();
  }}

  function makeSelect(id, labelText, values, currentVal, onChange) {{
    var wrap = document.createElement("label");
    wrap.textContent = labelText + " ";
    var sel = document.createElement("select");
    sel.id = id;
    (values || []).forEach(function (v) {{
      var opt = document.createElement("option");
      opt.value = v;
      opt.textContent = v;
      if (v === currentVal) opt.selected = true;
      sel.appendChild(opt);
    }});
    sel.addEventListener("change", function () {{ onChange(sel.value); }});
    wrap.appendChild(sel);
    return wrap;
  }}

  function activeSeat() {{
    for (var i = 0; i < launcherState.seats.length; i += 1) {{
      if (launcherState.seats[i].id === launcherState.activeSeatId) return launcherState.seats[i];
    }}
    return null;
  }}

  function buildHudStrip(container) {{
    var bar = document.createElement("div");
    bar.className = "hud-metrics";
    var left = document.createElement("div");
    left.className = "hud-banner";
    left.textContent = "Hot Context: Pointer-Only Session Continuity · Clean-Room SSoT Graph";
    var kpis = document.createElement("div");
    kpis.className = "hud-kpis";
    var activeCount = launcherState.seats.filter(function (s) {{ return s.status !== "reaped"; }}).length;
    [
      ["TOTAL NODES", "548"],
      ["RESOLVED EDGES", "212"],
      ["LIVE SEATS", String(activeCount)],
      ["ALERTS", "1"],
      ["PLANE", "READ ONLY"]
    ].forEach(function (pair) {{
      var d = document.createElement("div");
      d.className = "hud-kpi";
      var k = document.createElement("span");
      k.className = "k";
      k.textContent = pair[0];
      var v = document.createElement("span");
      v.className = "v";
      v.textContent = pair[1];
      d.appendChild(k);
      d.appendChild(v);
      kpis.appendChild(d);
    }});
    bar.appendChild(left);
    bar.appendChild(kpis);
    container.appendChild(bar);
  }}

  function buildExplorerRail(container) {{
    var meta = document.createElement("div");
    meta.className = "explorer-meta";
    meta.textContent = "schema: graph | source: cockpit_projector | sha256: verified | nodes: 548 | edges: 212";
    container.appendChild(meta);
    var ul = document.createElement("ul");
    ul.className = "rule-list";
    [
      ["N01", "Orbital Star-Map Canvas"],
      ["N02", "Pointer-Only Vault Graph"],
      ["N03", "Quarry Option Verification"],
      ["N04", "Loopback Action Bridge"],
      ["N05", "Cross-Family Triad Audit"],
      ["N06", "Zero-CDN Embedded PTY"],
      ["N07", "Read-Only Focus Lease"],
      ["N08", "Orphan-Zero Reap Proof"]
    ].forEach(function (row) {{
      var li = document.createElement("li");
      var s1 = document.createElement("span");
      s1.className = "rule-id";
      s1.textContent = row[0];
      var s2 = document.createElement("span");
      s2.textContent = row[1];
      li.appendChild(s1);
      li.appendChild(s2);
      ul.appendChild(li);
    }});
    container.appendChild(ul);
  }}

  function buildStarMapAndInspector(container, groupId) {{
    var wrap = document.createElement("div");
    wrap.className = "starmap-wrap";

    var mapBox = document.createElement("div");
    var parser = new DOMParser();
    var svgDoc = parser.parseFromString(svgs[groupId] || "", "image/svg+xml");
    if (svgDoc && svgDoc.documentElement && svgDoc.documentElement.nodeName === "svg") {{
      mapBox.appendChild(document.importNode(svgDoc.documentElement, true));
    }}
    var legend = document.createElement("div");
    legend.className = "legend-bar";
    ["POLARIS Goal", "NOW Active", "NEXT Queue", "LATER Backlog", "LIVE Panes", "TELEMETRY CPU/GPU"].forEach(function (lbl) {{
      var sp = document.createElement("span");
      sp.textContent = "\u25CF " + lbl;
      legend.appendChild(sp);
    }});
    mapBox.appendChild(legend);
    wrap.appendChild(mapBox);

    var insp = document.createElement("aside");
    insp.className = "inspector-dock";
    insp.id = "now-ring-inspector";
    var info = (initial.node_details || {{}})[selectedNodeId] || (initial.node_details || {{}})["guard-gate"];
    var rLbl = document.createElement("div");
    rLbl.className = "inspector-ring";
    rLbl.textContent = (info.ring || "NOW RING") + " · " + (info.status || "ok");
    var tLbl = document.createElement("div");
    tLbl.className = "inspector-title";
    tLbl.textContent = info.title;
    var nLbl = document.createElement("div");
    nLbl.style.fontSize = "11px";
    nLbl.style.color = "#A9BBCB";
    nLbl.textContent = info.note || "";
    var kv = document.createElement("div");
    kv.style.fontSize = "10.5px";
    kv.style.fontFamily = "ui-monospace, Consolas, monospace";
    kv.textContent = "category: " + (info.category || "-") + " | degree: " + (info.degree || 0) + " | path: " + (info.path || "-");
    var tags = document.createElement("div");
    tags.className = "tag-row";
    (info.tags || []).forEach(function (tg) {{
      var ch = document.createElement("span");
      ch.className = "tag-chip";
      ch.textContent = tg;
      tags.appendChild(ch);
    }});
    var popBtn = document.createElement("button");
    popBtn.type = "button";
    popBtn.textContent = "Open Full Detail Modal";
    popBtn.addEventListener("click", function () {{ openNodeModal(selectedNodeId); }});
    insp.appendChild(rLbl);
    insp.appendChild(tLbl);
    insp.appendChild(nLbl);
    insp.appendChild(kv);
    insp.appendChild(tags);
    insp.appendChild(popBtn);
    wrap.appendChild(insp);

    container.appendChild(wrap);
  }}

  function buildInteractiveLauncherPty(container) {{
    var row1 = document.createElement("div");
    row1.className = "launcher-row";
    row1.appendChild(makeSelect("pty-family", "Family", catalog.families, launcherState.family, function (v) {{
      launcherState.family = v;
      launcherState.model = defaultModelFor(v);
      render();
    }}));
    var famModels = (catalog.models_by_family || {{}})[launcherState.family] || ["model-default"];
    row1.appendChild(makeSelect("pty-model", "Model", famModels, launcherState.model, function (v) {{
      launcherState.model = v;
      exportJson();
    }}));
    row1.appendChild(makeSelect("pty-effort", "Effort", catalog.efforts, launcherState.effort, function (v) {{
      launcherState.effort = v;
      exportJson();
    }}));
    container.appendChild(row1);

    var row2 = document.createElement("div");
    row2.className = "launcher-row";
    row2.appendChild(makeSelect("pty-transport", "PTY", catalog.transports, launcherState.transport, function (v) {{
      launcherState.transport = v;
      exportJson();
    }}));
    row2.appendChild(makeSelect("pty-workspace", "Workspace", catalog.workspaces, launcherState.workspace, function (v) {{
      launcherState.workspace = v;
      exportJson();
    }}));
    row2.appendChild(makeSelect("pty-permission", "Perm", catalog.permissions, launcherState.permission, function (v) {{
      launcherState.permission = v;
      exportJson();
    }}));
    container.appendChild(row2);

    var row3 = document.createElement("div");
    row3.className = "launcher-row";
    var btnLaunch = document.createElement("button");
    btnLaunch.type = "button";
    btnLaunch.id = "pty-btn-launch";
    btnLaunch.className = "ok";
    btnLaunch.textContent = "+ Launch Tab";
    btnLaunch.addEventListener("click", function () {{
      launcherState.seq += 1;
      var sid = "seat-" + launcherState.family + "-" + launcherState.seq;
      var seat = {{
        id: sid,
        family: launcherState.family,
        model: launcherState.model,
        effort: launcherState.effort,
        transport: launcherState.transport,
        workspace: launcherState.workspace,
        permission: launcherState.permission,
        birth: "birth:" + sid + ":" + Date.now(),
        status: "running",
        readOnly: true,
        lines: [
          "[LAUNCH] " + sid + " family=" + launcherState.family + " model=" + launcherState.model + " effort=" + launcherState.effort,
          "[PTY] transport=" + launcherState.transport + " workspace=" + launcherState.workspace + " perm=" + launcherState.permission,
          "[LEASE] mode=READ_ONLY (click Take Control to type; birth verified)"
        ]
      }};
      launcherState.seats.push(seat);
      launcherState.activeSeatId = sid;
      render();
    }});
    row3.appendChild(btnLaunch);

    var cur = activeSeat();
    var btnCtrl = document.createElement("button");
    btnCtrl.type = "button";
    btnCtrl.id = "pty-btn-control";
    btnCtrl.disabled = !cur || cur.status === "reaped";
    btnCtrl.textContent = (cur && !cur.readOnly) ? "Release Control" : "Take Control";
    btnCtrl.addEventListener("click", function () {{
      var s = activeSeat();
      if (!s || s.status === "reaped") return;
      s.readOnly = !s.readOnly;
      s.lines.push("[HANDOFF] " + (s.readOnly ? "RO_HANDOFF=ON (read-only)" : "RO_HANDOFF=OFF (control granted)"));
      render();
    }});
    row3.appendChild(btnCtrl);

    var btnReap = document.createElement("button");
    btnReap.type = "button";
    btnReap.id = "pty-btn-reap";
    btnReap.className = "danger";
    btnReap.disabled = !cur || cur.status === "reaped";
    btnReap.textContent = "End & Reap";
    btnReap.addEventListener("click", function () {{
      var s = activeSeat();
      if (!s || s.status === "reaped") return;
      s.status = "reaped";
      s.readOnly = true;
      s.lines.push("[REAP] verified birth=" + s.birth + " | status=reaped | orphans=0 | lease=released");
      render();
    }});
    row3.appendChild(btnReap);
    container.appendChild(row3);

    var tabs = document.createElement("div");
    tabs.className = "seat-tab-bar";
    tabs.id = "pty-seat-tabs";
    launcherState.seats.forEach(function (s) {{
      var pill = document.createElement("button");
      pill.type = "button";
      pill.className = "seat-pill" + (s.id === launcherState.activeSeatId ? " active" : "");
      pill.textContent = s.id + " [" + (s.status === "reaped" ? "REAPED" : (s.readOnly ? "RO" : "CTRL")) + "]";
      pill.addEventListener("click", function () {{ launcherState.activeSeatId = s.id; render(); }});
      tabs.appendChild(pill);
    }});
    container.appendChild(tabs);

    var screen = document.createElement("pre");
    screen.id = "pty-terminal-log";
    screen.className = "pty-screen";
    screen.setAttribute("data-terminal-engine", cur ? cur.transport : launcherState.transport);
    screen.setAttribute("role", "log");
    screen.textContent = cur ? cur.lines.join("\\n") : "[IDLE] Click '+ Launch Tab' to start a seat.";
    container.appendChild(screen);

    var inRow = document.createElement("div");
    inRow.className = "pty-input-row";
    var inp = document.createElement("input");
    inp.id = "pty-input-line";
    inp.placeholder = (cur && !cur.readOnly && cur.status === "running") ? "Send command to embedded PTY..." : "Click Take Control to send PTY input...";
    inp.disabled = !cur || cur.readOnly || cur.status !== "running";
    var btnSend = document.createElement("button");
    btnSend.type = "button";
    btnSend.id = "pty-btn-send";
    btnSend.textContent = "Send";
    btnSend.disabled = inp.disabled;
    function sendLine() {{
      var s = activeSeat();
      var val = inp.value.trim();
      if (!s || s.readOnly || s.status !== "running" || !val) return;
      s.lines.push("> " + val);
      s.lines.push("[" + s.transport + "] ack bytes=" + val.length + " (birth_ok)");
      inp.value = "";
      render();
    }}
    btnSend.addEventListener("click", sendLine);
    inp.addEventListener("keydown", function (ev) {{ if (ev.key === "Enter") {{ ev.preventDefault(); sendLine(); }} }});
    var btnCtrlC = document.createElement("button");
    btnCtrlC.type = "button";
    btnCtrlC.id = "pty-btn-ctrlc";
    btnCtrlC.textContent = "Ctrl+C";
    btnCtrlC.disabled = inp.disabled;
    btnCtrlC.addEventListener("click", function () {{
      var s = activeSeat();
      if (!s || s.readOnly || s.status !== "running") return;
      s.lines.push("^C [SIGINT forwarded to PTY]");
      render();
    }});
    inRow.appendChild(inp);
    inRow.appendChild(btnSend);
    inRow.appendChild(btnCtrlC);
    container.appendChild(inRow);

    var roster = document.createElement("div");
    roster.className = "roster-list";
    launcherState.seats.forEach(function (s) {{
      var r = document.createElement("div");
      r.className = "roster-row";
      var lhs = document.createElement("span");
      lhs.textContent = s.id + " · " + s.family + " (" + s.effort + ")";
      var rhs = document.createElement("span");
      rhs.style.color = s.status === "reaped" ? "#E96A6A" : (s.readOnly ? "#5BC4E2" : "#4FBF8B");
      rhs.textContent = s.status === "reaped" ? "REAPED" : (s.readOnly ? "READ ONLY" : "CTRL");
      r.appendChild(lhs);
      r.appendChild(rhs);
      roster.appendChild(r);
    }});
    container.appendChild(roster);
  }}

  function buildQuarryDrawer(container, groupId) {{
    var top = document.createElement("div");
    top.className = "quarry-top";
    var sum = document.createElement("span");
    sum.style.color = "var(--ink)";
    sum.textContent = "Quarry Decision Proposal · Append-only ledger (select an option or record custom directive)";
    var actions = document.createElement("div");
    actions.style.display = "flex";
    actions.style.gap = "6px";
    var btnRadar = document.createElement("button");
    btnRadar.type = "button";
    btnRadar.id = "quarry-toggle-radar";
    btnRadar.textContent = quarryRadarExpanded ? "Hide Detailed ROI Radar" : "Expand Detailed ROI Radar";
    btnRadar.addEventListener("click", function () {{ quarryRadarExpanded = !quarryRadarExpanded; render(); }});
    var btnRec = document.createElement("button");
    btnRec.type = "button";
    btnRec.className = "gold";
    btnRec.textContent = "Record Selected Option";
    btnRec.addEventListener("click", function () {{
      quarryLog.push("recorded:" + selectedQuarryId);
      render();
    }});
    actions.appendChild(btnRadar);
    actions.appendChild(btnRec);
    top.appendChild(sum);
    top.appendChild(actions);
    container.appendChild(top);

    var radarPanel = document.createElement("div");
    radarPanel.className = "quarry-radar-panel";
    if (!quarryRadarExpanded) radarPanel.setAttribute("hidden", "hidden");
    var parser = new DOMParser();
    var svgDoc = parser.parseFromString(svgs[groupId] || "", "image/svg+xml");
    if (svgDoc && svgDoc.documentElement && svgDoc.documentElement.nodeName === "svg") {{
      radarPanel.appendChild(document.importNode(svgDoc.documentElement, true));
    }}
    var rNote = document.createElement("div");
    rNote.style.fontSize = "11px";
    rNote.textContent = "5-Axis Weighted ROI Breakdown (Short ROI 20% · Long ROI 35% · Risk Containment 20% · Coverage 15% · Rollback Agility 10%).";
    radarPanel.appendChild(rNote);
    container.appendChild(radarPanel);

    var cards = document.createElement("div");
    cards.className = "quarry-cards";
    (initial.quarry_options || []).forEach(function (opt) {{
      var c = document.createElement("div");
      c.className = "q-card" + (opt.id === selectedQuarryId ? " selected" : "");
      var head = document.createElement("div");
      head.style.display = "flex";
      head.style.justifyContent = "space-between";
      var t = document.createElement("span");
      t.className = "q-tier";
      t.textContent = opt.tier;
      var sc = document.createElement("span");
      sc.className = "q-score";
      sc.textContent = String(opt.score) + " / 100";
      head.appendChild(t);
      head.appendChild(sc);
      var lbl = document.createElement("div");
      lbl.style.color = "var(--ink)";
      lbl.style.fontSize = "11.5px";
      lbl.textContent = opt.label;
      var selBtn = document.createElement("button");
      selBtn.type = "button";
      selBtn.textContent = (opt.id === selectedQuarryId) ? "Selected" : "Select";
      selBtn.addEventListener("click", function () {{ selectedQuarryId = opt.id; render(); }});
      c.appendChild(head);
      c.appendChild(lbl);
      c.appendChild(selBtn);
      cards.appendChild(c);
    }});
    container.appendChild(cards);

    var cust = document.createElement("div");
    cust.className = "quarry-custom";
    var cInp = document.createElement("input");
    cInp.placeholder = "Enter custom instruction or override rationale...";
    var cBtn = document.createElement("button");
    cBtn.type = "button";
    cBtn.textContent = "Record Custom";
    cBtn.addEventListener("click", function () {{
      var v = cInp.value.trim();
      if (!v) return;
      quarryLog.push("custom:" + v);
      cInp.value = "";
      render();
    }});
    cust.appendChild(cInp);
    cust.appendChild(cBtn);
    container.appendChild(cust);

    if (quarryLog.length) {{
      var st = document.createElement("div");
      st.style.marginTop = "5px";
      st.style.color = "var(--ok)";
      st.style.fontSize = "10.5px";
      st.textContent = "Append-only ledger (" + quarryLog.length + "): " + quarryLog[quarryLog.length - 1];
      container.appendChild(st);
    }}
  }}

  function render() {{
    var grid = document.getElementById("layout-grid");
    grid.textContent = "";
    initial.allowed_zones.forEach(function (zoneName) {{
      var z = document.createElement("section");
      z.className = "zone";
      z.setAttribute("data-zone", zoneName);
      var head = document.createElement("div");
      head.className = "zone-head";
      var zTitle = document.createElement("span");
      zTitle.textContent = "Zone: " + zoneName;
      var zHint = document.createElement("span");
      zHint.textContent = "Drop tile here";
      head.appendChild(zTitle);
      head.appendChild(zHint);
      z.appendChild(head);

      z.addEventListener("dragover", function (ev) {{ ev.preventDefault(); z.classList.add("drag-over"); }});
      z.addEventListener("dragleave", function () {{ z.classList.remove("drag-over"); }});
      z.addEventListener("drop", function (ev) {{
        ev.preventDefault();
        z.classList.remove("drag-over");
        if (!dragId) return;
        groups.forEach(function (g) {{ if (g.id === dragId) g.zone = zoneName; }});
        render();
      }});

      groups.filter(function (g) {{ return g.zone === zoneName; }}).forEach(function (g) {{
        var tile = document.createElement("article");
        tile.className = "tile";
        tile.setAttribute("draggable", "true");
        tile.setAttribute("data-group-id", g.id);
        tile.setAttribute("data-collapsed", collapsed[g.id] ? "1" : "0");
        tile.addEventListener("dragstart", function (ev) {{
          if (ev.target && ["INPUT", "SELECT", "BUTTON"].indexOf(ev.target.tagName) >= 0) {{ ev.preventDefault(); return; }}
          dragId = g.id;
          tile.classList.add("dragging");
        }});
        tile.addEventListener("dragend", function () {{ dragId = null; tile.classList.remove("dragging"); }});

        var th = document.createElement("div");
        th.className = "tile-head";
        var tt = document.createElement("span");
        tt.className = "tile-title";
        tt.textContent = "\u2630 " + g.title;
        th.appendChild(tt);
        var right = document.createElement("div");
        right.style.display = "flex";
        right.style.gap = "5px";
        right.style.alignItems = "center";
        var b = document.createElement("span");
        b.className = "badge";
        b.textContent = g.badge;
        var mv = document.createElement("button");
        mv.type = "button";
        mv.className = "move-zone-btn";
        mv.textContent = "Move Zone";
        mv.addEventListener("click", function () {{ cycleZone(g.id); }});
        var tog = document.createElement("button");
        tog.type = "button";
        tog.className = "toggle-btn";
        tog.setAttribute("aria-expanded", collapsed[g.id] ? "false" : "true");
        tog.textContent = collapsed[g.id] ? "Expand" : "Collapse";
        tog.addEventListener("click", function () {{ collapsed[g.id] = !collapsed[g.id]; render(); }});
        right.appendChild(b);
        right.appendChild(mv);
        right.appendChild(tog);
        th.appendChild(right);
        tile.appendChild(th);

        var body = document.createElement("div");
        body.className = "tile-body";
        if (g.preview_kind === "hud_strip_interactive") {{
          buildHudStrip(body);
        }} else if (g.preview_kind === "explorer_interactive") {{
          buildExplorerRail(body);
        }} else if (g.preview_kind === "starmap_interactive") {{
          buildStarMapAndInspector(body, g.id);
        }} else if (g.preview_kind === "launcher_pty_interactive") {{
          buildInteractiveLauncherPty(body);
        }} else if (g.preview_kind === "quarry_drawer_interactive") {{
          buildQuarryDrawer(body, g.id);
        }} else {{
          var pbox = document.createElement("div");
          pbox.className = "preview-box";
          var parser = new DOMParser();
          var svgDoc = parser.parseFromString(svgs[g.id] || "", "image/svg+xml");
          if (svgDoc && svgDoc.documentElement && svgDoc.documentElement.nodeName === "svg") {{
            pbox.appendChild(document.importNode(svgDoc.documentElement, true));
          }}
          body.appendChild(pbox);
        }}
        tile.appendChild(body);
        z.appendChild(tile);
      }});
      grid.appendChild(z);
    }});

    document.querySelectorAll(".demo-node").forEach(function (el) {{
      el.addEventListener("click", function () {{ openNodeModal(el.getAttribute("data-node-id")); }});
    }});
    exportJson();
  }}

  document.getElementById("btn-expand-all").addEventListener("click", function () {{ groups.forEach(function (g) {{ collapsed[g.id] = false; }}); render(); }});
  document.getElementById("btn-collapse-all").addEventListener("click", function () {{ groups.forEach(function (g) {{ collapsed[g.id] = true; }}); render(); }});
  document.getElementById("btn-reset").addEventListener("click", function () {{
    groups = JSON.parse(JSON.stringify(initial.feature_groups));
    groups.forEach(function (g) {{ collapsed[g.id] = !g.default_expanded; }});
    render();
  }});
  document.getElementById("btn-export").addEventListener("click", exportJson);
  document.getElementById("modal-close").addEventListener("click", function () {{
    var dlg = document.getElementById("node-detail-modal");
    if (typeof dlg.close === "function") {{ dlg.close(); }} else {{ dlg.removeAttribute("open"); }}
  }});
  render();
}}());
</script>
</body>
</html>
"""


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Patchwork-OS canonical drag-and-drop Cockpit template generator.")
    add_three_layer_cli_arguments(ap)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-groups")
    sub.add_parser("validate-layout")
    p_ren = sub.add_parser("render")
    p_ren.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config_json, args.input_json, args.manual_set)
        if args.cmd == "list-groups":
            v = validate_layout(cfg, cfg)
            print(json.dumps({"ok": True, "groups": [g["id"] for g in v["feature_groups"]], "layout_sha256": v["layout_sha256"]}, indent=2))
            return 0
        if args.cmd == "validate-layout":
            v = validate_layout(cfg, cfg)
            print(json.dumps(v, indent=2))
            return 0
        if args.cmd == "render":
            html_text = render_html(cfg, cfg)
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(html_text, encoding="utf-8", newline="\n")
            print(json.dumps({"ok": True, "out": str(out_path), "bytes": len(html_text.encode("utf-8")), "sha256": _sha256_text(html_text)}, indent=2))
            return 0
        return 1
    except (ConfigRefusal, TemplateGeneratorError) as exc:
        print(json.dumps({"ok": False, "code": exc.code, "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
