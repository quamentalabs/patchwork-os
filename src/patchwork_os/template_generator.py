# SPDX-License-Identifier: Apache-2.0
"""Clean-room canonical CLI & interactive HTML5 drag-and-drop Cockpit template generator.

Generates a standalone, zero-external-asset HTML layout studio where operators can
click-and-drag (or keyboard-move) modular Cockpit feature groups (ROI selector
expand/collapse, memory & alerts dock, node-click detail popup, embedded vanilla-UI
PTY/WSL terminal + 5-runtime x model x effort launch/reap console, visual preview SVG
gallery, terminal dock, pull-only mailbox) across layout zones and export canonical JSON.
Follows Patchwork-OS 3-layer locked config precedence: `config-json < input-json < --set`.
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
    if kind == "radar_svg":
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 110" width="220" height="110" role="img" aria-label="ROI radar preview">'
            '<polygon points="110,12 162,42 146,96 74,96 58,42" fill="none" stroke="#4A5560"/>'
            '<polygon points="110,22 152,46 138,88 82,86 68,46" fill="rgba(108,197,220,0.28)" stroke="#6CC5DC" stroke-width="2"/>'
            '<text x="110" y="10" text-anchor="middle" fill="#9AA7B4" font-size="9">ROI</text>'
            '<text x="172" y="46" fill="#9AA7B4" font-size="9">Risk</text>'
            '<text x="152" y="106" fill="#9AA7B4" font-size="9">Speed</text>'
            '<text x="48" y="106" fill="#9AA7B4" font-size="9">Parity</text>'
            '<text x="36" y="46" fill="#9AA7B4" font-size="9">Proof</text>'
            '</svg>'
        )
    if kind == "alerts_svg":
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 90" width="220" height="90" role="img" aria-label="Memory and alerts preview">'
            '<rect x="6" y="8" width="208" height="22" rx="5" fill="#1E2B38" stroke="#7CC98B"/>'
            '<text x="16" y="23" fill="#7CC98B" font-size="10">OK: 4-Way Sync Parity Verified</text>'
            '<rect x="6" y="36" width="208" height="22" rx="5" fill="#2A2218" stroke="#F5A65B"/>'
            '<text x="16" y="51" fill="#F5A65B" font-size="10">ALERT: Pending Operator Decision</text>'
            '<rect x="6" y="64" width="208" height="20" rx="5" fill="#182028" stroke="#4A5560"/>'
            '<text x="16" y="78" fill="#9AA7B4" font-size="9">Pointer: checkpoint.json (body-free)</text>'
            '</svg>'
        )
    if kind == "graph_svg":
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 100" width="220" height="100" role="img" aria-label="Interactive node graph preview">'
            '<line x1="48" y1="50" x2="110" y2="26" stroke="#6CC5DC" stroke-width="1.5"/>'
            '<line x1="48" y1="50" x2="110" y2="74" stroke="#6CC5DC" stroke-width="1.5"/>'
            '<line x1="110" y1="26" x2="176" y2="50" stroke="#7CC98B" stroke-width="1.5"/>'
            '<line x1="110" y1="74" x2="176" y2="50" stroke="#F5A65B" stroke-width="1.5"/>'
            '<g class="demo-node" data-node-id="hub-ssot" tabindex="0"><circle cx="48" cy="50" r="14" fill="#182028" stroke="#6CC5DC" stroke-width="2"/><text x="48" y="53" text-anchor="middle" fill="#E6EDF3" font-size="8">SSoT</text></g>'
            '<g class="demo-node" data-node-id="roi-engine" tabindex="0"><circle cx="110" cy="26" r="14" fill="#182028" stroke="#7CC98B" stroke-width="2"/><text x="110" y="29" text-anchor="middle" fill="#E6EDF3" font-size="8">ROI</text></g>'
            '<g class="demo-node" data-node-id="guard-gate" tabindex="0"><circle cx="110" cy="74" r="14" fill="#182028" stroke="#F5A65B" stroke-width="2"/><text x="110" y="77" text-anchor="middle" fill="#E6EDF3" font-size="8">Gate</text></g>'
            '<g class="demo-node" data-node-id="vla-seat" tabindex="0"><circle cx="176" cy="50" r="14" fill="#182028" stroke="#6CC5DC" stroke-width="2"/><text x="176" y="53" text-anchor="middle" fill="#E6EDF3" font-size="8">Seat</text></g>'
            '</svg>'
        )
    if kind == "terminal_svg":
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 84" width="220" height="84" role="img" aria-label="Multi-runtime terminal preview">'
            '<rect x="6" y="6" width="208" height="72" rx="6" fill="#0B0F14" stroke="#4A5560"/>'
            '<text x="14" y="24" fill="#7CC98B" font-size="9">claude | codex | agy | kiro | muse</text>'
            '<text x="14" y="44" fill="#6CC5DC" font-size="9">&gt; pwos verify --scope full</text>'
            '<text x="14" y="62" fill="#E6EDF3" font-size="9">PASS: 5-runtime continuity identical</text>'
            '</svg>'
        )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 74" width="220" height="74" role="img" aria-label="Module preview">'
        '<rect x="6" y="8" width="208" height="58" rx="6" fill="#141C24" stroke="#4A5560"/>'
        '<text x="18" y="34" fill="#6CC5DC" font-size="10">Modular Patchwork-OS Tile</text>'
        '<text x="18" y="52" fill="#9AA7B4" font-size="9">Drag handle or use Move Zone button</text>'
        '</svg>'
    )


def render_html(cfg: Mapping[str, Any], layout: Mapping[str, Any]) -> str:
    validated = validate_layout(cfg, layout)
    title = html.escape(str(cfg.get("default_title") or "Patchwork-OS Cockpit Layout Studio"))
    zones = list(cfg["allowed_zones"])
    catalog = cfg.get("runtime_launch_catalog") or {
        "families": ["claude", "codex", "agy", "kiro", "muse"],
        "models_by_family": {
            "claude": ["model-opus-tier", "model-sonnet-tier"],
            "codex": ["model-frontier-tier", "model-mini-tier"],
            "agy": ["model-pro-tier", "model-flash-tier"],
            "kiro": ["model-reasoning-tier", "model-fast-tier"],
            "muse": ["model-wonder-tier", "model-lite-tier"],
        },
        "efforts": ["low", "medium", "high", "xhigh"],
        "transports": ["zero-cdn-ansi-pty", "native-posix-pty", "win-conpty", "wsl-pty-bridge", "local-xterm-js"],
        "workspaces": ["isolated-worktree", "read-only-ssot", "workspace-home"],
        "permissions": ["standard-safe", "workspace-auto", "explicit-opt-in-bypass"],
    }
    payload = {
        "schema_version": 1,
        "kind": "pwos-cockpit-layout-state",
        "allowed_zones": zones,
        "layout_sha256": validated["layout_sha256"],
        "feature_groups": validated["feature_groups"],
        "runtime_launch_catalog": catalog,
        "node_details": {
            "hub-ssot": {"title": "Canonical SSoT Hub", "ports": ["config-json", "input-json", "hash-ledger"], "status": "verified"},
            "roi-engine": {"title": "5-Axis ROI Selector", "ports": ["radar-svg", "expand-collapse", "decision-receipt"], "status": "verified"},
            "guard-gate": {"title": "Fail-Loud Anti-Monkey-Patch Gate", "ports": ["pre-tool-use", "z10-lint", "git-diff-rca"], "status": "fail_closed"},
            "vla-seat": {"title": "Cross-Family Seat (PTY + Launch/Reap)", "ports": ["zero-cdn-ansi-pty", "wsl-pty-bridge", "orphan-zero-reap"], "status": "active"},
        },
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
:root {{ --bg:#0E1318; --panel:#161F28; --card:#1C2733; --ink:#E6EDF3; --muted:#9AA7B4; --accent:#6CC5DC; --ok:#7CC98B; --warn:#F5A65B; --bad:#FF6B6B; --edge:#384654; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; font:14px/1.45 system-ui, -apple-system, sans-serif; background:var(--bg); color:var(--ink); }}
header {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:10px; padding:12px 18px; border-bottom:1px solid var(--edge); background:#121921; }}
header h1 {{ margin:0; font-size:16px; }}
.toolbar {{ display:flex; gap:8px; flex-wrap:wrap; }}
button {{ background:transparent; color:var(--ink); border:1px solid var(--accent); border-radius:6px; padding:5px 10px; cursor:pointer; font-size:12px; }}
button:hover {{ background:rgba(108,197,220,0.14); }}
button:disabled {{ opacity:.4; cursor:not-allowed; }}
button.danger {{ border-color:var(--bad); color:var(--bad); }}
button.ok {{ border-color:var(--ok); color:var(--ok); }}
select, input {{ background:#0B1016; color:var(--ink); border:1px solid var(--edge); border-radius:5px; padding:4px 7px; font-size:12px; }}
.grid {{ display:grid; grid-template-columns:1fr 1fr; gap:14px; padding:14px; }}
.zone {{ background:var(--panel); border:1px dashed var(--edge); border-radius:10px; padding:12px; min-height:140px; transition:border-color .15s, background .15s; }}
.zone[data-zone="top_rail"], .zone[data-zone="bottom_dock"] {{ grid-column:1 / span 2; }}
.zone.drag-over {{ border-color:var(--accent); background:#182836; }}
.zone-head {{ display:flex; justify-content:space-between; align-items:center; margin-bottom:10px; font-size:11px; text-transform:uppercase; letter-spacing:.08em; color:var(--muted); }}
.tile {{ background:var(--card); border:1px solid var(--edge); border-radius:8px; padding:10px 12px; margin-bottom:10px; cursor:grab; }}
.tile.dragging {{ opacity:.45; border-color:var(--accent); }}
.tile-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; }}
.tile-title {{ font-weight:600; font-size:13px; }}
.badge {{ padding:2px 7px; border:1px solid var(--edge); border-radius:999px; font-size:11px; color:var(--accent); }}
.tile-body {{ margin-top:8px; color:var(--muted); font-size:12px; }}
.tile[data-collapsed="1"] .tile-body {{ display:none; }}
.preview-box {{ margin-top:8px; padding:8px; background:#0F161D; border:1px solid #26323F; border-radius:6px; overflow:auto; }}
.launcher-row {{ display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin-bottom:8px; }}
.launcher-row label {{ display:inline-flex; align-items:center; gap:4px; font-size:11px; color:var(--muted); }}
.seat-tab-bar {{ display:flex; flex-wrap:wrap; gap:6px; margin-bottom:8px; }}
.seat-pill {{ display:inline-flex; align-items:center; gap:6px; padding:3px 8px; border:1px solid var(--edge); border-radius:999px; font-size:11px; background:#121A22; color:var(--ink); cursor:pointer; }}
.seat-pill.active {{ border-color:var(--accent); color:var(--accent); }}
.pty-screen {{ margin:0; padding:8px; background:#090D12; border:1px solid #26323F; border-radius:6px; color:var(--ok); font:11.5px/1.4 ui-monospace, Consolas, monospace; min-height:92px; max-height:170px; overflow:auto; white-space:pre-wrap; }}
.pty-input-row {{ display:flex; gap:6px; margin-top:6px; }}
.pty-input-row input {{ flex:1; }}
.demo-node {{ cursor:pointer; }}
.demo-node:hover circle {{ stroke:#E6EDF3; }}
pre#export-json {{ margin:0 14px 18px; padding:12px; background:#0B1016; border:1px solid var(--edge); border-radius:8px; color:var(--ok); font-size:12px; overflow:auto; max-height:240px; }}
dialog#node-detail-modal {{ background:var(--panel); color:var(--ink); border:1px solid var(--accent); border-radius:10px; max-width:460px; width:92%; padding:16px; }}
dialog::backdrop {{ background:rgba(0,0,0,0.65); }}
</style>
</head>
<body>
<header>
  <div>
    <h1>{title}</h1>
    <div style="font-size:12px;color:var(--muted);">Drag-and-drop or keyboard-move grouped Cockpit features · Embedded Vanilla-UI PTY/WSL Terminal &amp; Runtime×Model×Effort Launch/Reap · Export canonical JSON</div>
  </div>
  <div class="toolbar">
    <button type="button" id="btn-expand-all">Expand All</button>
    <button type="button" id="btn-collapse-all">Collapse All</button>
    <button type="button" id="btn-reset">Reset Layout</button>
    <button type="button" id="btn-export">Export Layout JSON</button>
  </div>
</header>

<main class="grid" id="layout-grid"></main>
<pre id="export-json" aria-label="Exported layout JSON"></pre>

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

  var launcherState = {{
    family: (catalog.families && catalog.families[0]) || "claude",
    model: "",
    effort: "high",
    transport: (catalog.transports && catalog.transports[0]) || "zero-cdn-ansi-pty",
    workspace: (catalog.workspaces && catalog.workspaces[0]) || "isolated-worktree",
    permission: (catalog.permissions && catalog.permissions[0]) || "standard-safe",
    seq: 0,
    activeSeatId: null,
    seats: []
  }};
  function defaultModelFor(fam) {{
    var list = (catalog.models_by_family || {{}})[fam] || ["model-default"];
    return list[0];
  }}
  launcherState.model = defaultModelFor(launcherState.family);

  function openNodeModal(nodeId) {{
    var info = (initial.node_details || {{}})[nodeId] || {{ title: nodeId, ports: ["inspect"], status: "unknown" }};
    document.getElementById("modal-title").textContent = info.title + " (" + nodeId + ")";
    document.getElementById("modal-meta").textContent = "Status: " + info.status;
    var ul = document.getElementById("modal-ports");
    ul.textContent = "";
    (info.ports || []).forEach(function (p) {{
      var li = document.createElement("li");
      li.textContent = p;
      ul.appendChild(li);
    }});
    var dlg = document.getElementById("node-detail-modal");
    if (typeof dlg.showModal === "function") {{ dlg.showModal(); }} else {{ dlg.setAttribute("open", "open"); }}
  }}

  function exportJson() {{
    var out = {{
      schema_version: 1,
      kind: "pwos-cockpit-layout-export",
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
      }}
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
    row2.appendChild(makeSelect("pty-permission", "Permission", catalog.permissions, launcherState.permission, function (v) {{
      launcherState.permission = v;
      exportJson();
    }}));

    var btnLaunch = document.createElement("button");
    btnLaunch.type = "button";
    btnLaunch.id = "pty-btn-launch";
    btnLaunch.className = "ok";
    btnLaunch.textContent = "+ Launch Seat";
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
    row2.appendChild(btnLaunch);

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
    row2.appendChild(btnCtrl);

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
    row2.appendChild(btnReap);
    container.appendChild(row2);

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
    screen.setAttribute("data-terminal-engine", launcherState.transport);
    screen.setAttribute("role", "log");
    screen.textContent = cur ? cur.lines.join("\\n") : "[IDLE] Select Family x Model x Effort x PTY Transport and click '+ Launch Seat'. Starts READ ONLY; orphan-zero End & Reap supported.";
    container.appendChild(screen);

    var inRow = document.createElement("div");
    inRow.className = "pty-input-row";
    var inp = document.createElement("input");
    inp.id = "pty-input-line";
    inp.placeholder = (cur && !cur.readOnly && cur.status === "running") ? "Send command/line to embedded PTY..." : "Launch seat & Take Control to send PTY input...";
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
      zHint.textContent = "Drop feature tile here";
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
        right.style.gap = "6px";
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
        var desc = document.createElement("div");
        desc.textContent = g.description;
        var pbox = document.createElement("div");
        pbox.className = "preview-box";
        if (g.preview_kind === "launcher_pty_interactive") {{
          buildInteractiveLauncherPty(pbox);
        }} else {{
          var parser = new DOMParser();
          var svgDoc = parser.parseFromString(svgs[g.id] || "", "image/svg+xml");
          if (svgDoc && svgDoc.documentElement && svgDoc.documentElement.nodeName === "svg") {{
            pbox.appendChild(document.importNode(svgDoc.documentElement, true));
          }}
        }}
        body.appendChild(desc);
        body.appendChild(pbox);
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
