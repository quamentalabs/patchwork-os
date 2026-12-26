# SPDX-License-Identifier: Apache-2.0
"""Canonical LoggableBase ArtifactEngine: 3-layer locked config, ExitStack lifecycle, 8-tab studio & 1:1 Markdown."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..class_flow import ComponentRegistry, FlowComponentBase, FlowContext
from ..config_loader import ConfigRefusal, resolve_locked_config
from .anonymizer import CleanRoomLeakScanner, SyntheticShowcaseGenerator
from .base import (
    ArtifactComponentRegistry,
    ArtifactInitError,
    ArtifactRefusal,
    HtmlSerializer,
    Node,
)
from .components import register_default_components
from .sanitizer import ArtifactSanitizer

EXPECTED_KIND = "pwos-artifact-studio-config"
REQUIRED_LOCKED_KEYS = frozenset({
    "schema_version",
    "kind",
    "authority",
    "security_locked_keys",
    "allow_external_network",
    "forbid_inline_handlers",
    "cleanroom_scan_required",
    "max_manual_overrides",
})


def load_studio_config(
    config_json: str | Path | Mapping[str, Any] | None,
    input_json: str | Path | Mapping[str, Any] | None = None,
    set_pairs: Sequence[str] | None = None,
) -> dict[str, Any]:
    if config_json is None:
        raise ConfigRefusal("CONFIG_REQUIRED", "--config-json is required")
    cfg = resolve_locked_config(
        config_json,
        input_json,
        set_pairs,
        expected_kind=EXPECTED_KIND,
        allow_new_top_keys=(),
    )
    locked = set(cfg.get("security_locked_keys") or ())
    missing = sorted(REQUIRED_LOCKED_KEYS - locked)
    if missing:
        raise ArtifactRefusal("ART_REFUSE_MISSING_LOCKS", detail=",".join(missing))
    if cfg.get("allow_external_network") is not False:
        raise ArtifactRefusal("ART_REFUSE_EXTERNAL_NET_POLICY", detail="allow_external_network must be false")
    if cfg.get("forbid_inline_handlers") is not True:
        raise ArtifactRefusal("ART_REFUSE_INLINE_HANDLER_POLICY", detail="forbid_inline_handlers must be true")
    if cfg.get("cleanroom_scan_required") is not True:
        raise ArtifactRefusal("ART_REFUSE_CLEANROOM_POLICY", detail="cleanroom_scan_required must be true")
    return cfg


def _build_initial_waterfall_svg(wf: Mapping[str, Any]) -> tuple[Node, ...]:
    """Static high-contrast SVG waterfall chart (base + sum(deltas) == total, strokes >= #4A4A4A)."""
    bars: list[tuple[str, int, int, str]] = [("Base Premium", 0, int(wf["base"]), "#7AB3F0")]
    running = int(wf["base"])
    for d in wf["deltas"]:
        delta = int(d["delta"])
        nxt = running + delta
        lo, hi = (running, nxt) if delta >= 0 else (nxt, running)
        bars.append((str(d["label"]), lo, hi, "#F44200" if delta >= 0 else "#7CC98B"))
        running = nxt
    bars.append(("Net Total", 0, int(wf["total"]), "#F5A65B"))
    max_v = max(hi for _, _, hi, _ in bars) * 1.12
    nodes: list[Node] = [
        Node("rect", {"x": "0", "y": "0", "width": "760", "height": "280", "rx": "8", "fill": "#121212", "stroke": "#4A4A4A", "stroke-width": "1"}),
        Node("line", {"x1": "56", "y1": "230", "x2": "734", "y2": "230", "stroke": "#666666", "stroke-width": "1.2"}),
    ]
    n = len(bars)
    slot = 660.0 / max(1, n)
    for idx, (label, lo, hi, fill) in enumerate(bars):
        x = 64.0 + idx * slot
        w = max(24.0, slot - 18.0)
        y_hi = 230.0 - (hi / max_v) * 185.0
        y_lo = 230.0 - (lo / max_v) * 185.0
        h = max(4.0, y_lo - y_hi)
        nodes.append(Node("rect", {"x": f"{x:.1f}", "y": f"{y_hi:.1f}", "width": f"{w:.1f}", "height": f"{h:.1f}", "rx": "4", "fill": fill, "stroke": "#777777", "stroke-width": "1"}))
        val_txt = f"{hi - lo:+,}" if 0 < idx < n - 1 else f"{hi:,}"
        nodes.append(Node("text", {"x": f"{x + w / 2:.1f}", "y": f"{y_hi - 6:.1f}", "fill": "#EFEFEF", "font-size": "11", "text-anchor": "middle"}, (val_txt,)))
        nodes.append(Node("text", {"x": f"{x + w / 2:.1f}", "y": "250", "fill": "#BDBDBD", "font-size": "10", "text-anchor": "middle"}, (label[:13],)))
    return tuple(nodes)


def _build_initial_reputation_svg(rep: Sequence[Mapping[str, Any]]) -> tuple[Node, ...]:
    nodes: list[Node] = [
        Node("rect", {"x": "0", "y": "0", "width": "760", "height": "250", "rx": "8", "fill": "#121212", "stroke": "#4A4A4A", "stroke-width": "1"}),
    ]
    for idx, row in enumerate(rep):
        y = 22 + idx * 36
        score = float(row["score"])
        bw = (score / 100.0) * 440.0
        nodes.append(Node("text", {"x": "18", "y": str(y + 16), "fill": "#EFEFEF", "font-size": "12"}, (str(row["tier"]),)))
        nodes.append(Node("rect", {"x": "225", "y": str(y + 2), "width": "440", "height": "20", "rx": "4", "fill": "#1D1D1D", "stroke": "#4A4A4A", "stroke-width": "1"}))
        nodes.append(Node("rect", {"x": "225", "y": str(y + 2), "width": f"{bw:.1f}", "height": "20", "rx": "4", "fill": "#7CC98B" if score >= 85 else "#F5A65B", "stroke": "#888888", "stroke-width": "1"}))
        nodes.append(Node("text", {"x": "680", "y": str(y + 16), "fill": "#FFFFFF", "font-size": "12", "font-weight": "700"}, (f"{score:.0f} / 100",)))
    return tuple(nodes)


def _studio_css(tokens: Mapping[str, Any]) -> str:
    return (
        ":root{"
        f"--primary:{tokens.get('primary', '#F44200')};"
        f"--bg:{tokens.get('bg', '#0A0A0A')};"
        f"--card:{tokens.get('card', '#111111')};"
        f"--card2:{tokens.get('card2', '#171717')};"
        f"--ink:{tokens.get('ink', '#EFEFEF')};"
        f"--bright:{tokens.get('bright', '#FFFFFF')};"
        f"--muted:{tokens.get('muted', '#B4B4B4')};"
        f"--line:{tokens.get('line', '#2E2E2E')};"
        "--me:#F5A65B;--be:#7CC98B;--fe:#7AB3F0;--ai:#C792EA;--crit:#FF5C5C;}\n"
        "*{box-sizing:border-box}html,body{margin:0;padding:0;background:var(--bg);color:var(--ink);"
        "font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;line-height:1.5;overflow-x:hidden}"
        ".shell{max-width:1280px;margin:0 auto;padding:20px 18px 48px}"
        ".hero{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px 24px;margin-bottom:16px}"
        ".capsule{display:inline-block;font-size:11px;letter-spacing:.08em;padding:4px 10px;border-radius:999px;"
        "background:#24130C;color:#FF8B5E;border:1px solid #6E3219;margin-bottom:10px;font-weight:700}"
        ".hero h1{margin:4px 0 8px;font-size:26px;color:var(--bright)}.hero p{margin:0 0 12px;color:var(--muted);max-width:960px}"
        ".tag-row{display:flex;flex-wrap:wrap;gap:8px}.tag-pill{font-size:12px;padding:3px 10px;border-radius:999px;"
        "background:var(--card2);border:1px solid #3D3D3D;color:var(--ink)}"
        ".tab-bar{position:sticky;top:0;z-index:20;display:flex;flex-wrap:wrap;gap:6px;padding:10px 0;background:rgba(10,10,10,0.95);"
        "border-bottom:1px solid var(--line);margin-bottom:16px}"
        ".tab-pill{background:var(--card);color:var(--muted);border:1px solid #3A3A3A;border-radius:999px;padding:7px 13px;"
        "font-size:13px;font-weight:600;cursor:pointer}.tab-pill:hover{color:var(--bright);border-color:#686868}"
        ".tab-pill.active{background:var(--primary);color:#FFFFFF;border-color:var(--primary)}"
        ".tab-panel{display:none}.tab-panel.active{display:block}"
        ".kpi-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin-bottom:16px}"
        ".kpi-card{background:var(--card);border:1px solid #333;border-left:4px solid var(--primary);border-radius:10px;padding:14px}"
        ".kpi-card.hue-be{border-left-color:var(--be)}.kpi-card.hue-me{border-left-color:var(--me)}"
        ".kpi-card.hue-fe{border-left-color:var(--fe)}.kpi-card.hue-ai{border-left-color:var(--ai)}"
        ".kpi-label{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}"
        ".kpi-value{font-size:24px;font-weight:800;color:var(--bright);margin:4px 0}.kpi-sub{font-size:12px;color:var(--muted)}"
        ".card{background:var(--card);border:1px solid #2E2E2E;border-radius:12px;padding:18px;margin-bottom:16px}"
        ".card.hue-be{border-top:3px solid var(--be)}.card.hue-me{border-top:3px solid var(--me)}"
        ".card.hue-fe{border-top:3px solid var(--fe)}.card.hue-ai{border-top:3px solid var(--ai)}.card.hue-primary{border-top:3px solid var(--primary)}"
        ".eyebrow{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:#FF8B5E;font-weight:700;margin-bottom:4px}"
        ".card-title{margin:0 0 8px;font-size:18px;color:var(--bright)}.card-body{margin:0 0 12px;color:var(--muted);font-size:14px}"
        ".callout{background:#181410;border:1px solid #5B4326;border-left:4px solid var(--me);border-radius:8px;padding:10px 14px;margin:10px 0;font-size:13px;color:var(--ink)}"
        ".ctrl-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin:12px 0}"
        ".ctrl-field{background:var(--card2);border:1px solid #353535;border-radius:10px;padding:10px 12px}"
        ".ctrl-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}"
        ".ctrl-label{display:block;font-size:12px;font-weight:700;color:var(--ink);margin-bottom:4px}"
        ".ctrl-out{font-size:13px;font-weight:800;color:#FF8B5E}"
        ".ctrl-range{width:100%;accent-color:var(--primary);cursor:pointer}"
        ".ctrl-select,.ctrl-input{width:100%;background:#0F0F0F;color:var(--bright);border:1px solid #4A4A4A;border-radius:6px;padding:7px 9px;font-size:13px}"
        ".ctrl-check{display:flex;align-items:center;gap:8px;background:var(--card2);border:1px solid #353535;border-radius:10px;padding:10px 12px;font-size:13px;cursor:pointer}"
        ".tick-row{display:flex;flex-wrap:wrap;gap:4px;margin-top:8px}"
        ".tick-btn{background:#121212;color:var(--muted);border:1px solid #3F3F3F;border-radius:5px;padding:3px 7px;font-size:11px;cursor:pointer}"
        ".tick-btn.active{background:var(--primary);color:#FFF;border-color:var(--primary)}"
        ".btn-group-wrap{margin:10px 0}.btn-row{display:flex;flex-wrap:wrap;gap:6px}"
        ".seg-btn,.preset-btn{background:#181818;color:var(--ink);border:1px solid #4A4A4A;border-radius:7px;padding:6px 11px;font-size:12px;font-weight:600;cursor:pointer}"
        ".seg-btn.active{background:var(--primary);border-color:var(--primary);color:#FFF}"
        ".chip-set{margin:12px 0}.chip-list{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:8px}.preset-row{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:6px}"
        ".plan-chip{background:#191919;color:var(--bright);border:1px solid #555;border-radius:999px;padding:6px 12px;font-size:12px;font-weight:700;cursor:pointer}"
        ".plan-chip.crossed-out{text-decoration:line-through;color:#FF7B7B;border-color:#7A2B2B;background:#1A0E0E;opacity:0.72}"
        ".guard-toast{min-height:18px;font-size:12px;color:#F5A65B;font-weight:600}"
        ".chart-grid{display:grid;grid-template-columns:2fr 1fr;gap:14px;align-items:start}"
        "@media (max-width:900px){.chart-grid{grid-template-columns:1fr}}"
        ".chart-figure{margin:0;background:#101010;border:1px solid #2E2E2E;border-radius:10px;padding:10px}"
        "svg.diag{width:100%;height:auto;display:block}"
        ".fig-cap{font-size:12px;color:var(--muted);margin-top:6px}"
        ".tablewrap{overflow-x:auto;border:1px solid #333;border-radius:10px;margin:10px 0}"
        ".data-table{width:100%;border-collapse:collapse;font-size:13px}"
        ".data-table th,.data-table td{padding:8px 10px;border-bottom:1px solid #2A2A2A;text-align:left;white-space:nowrap}"
        ".data-table th{background:#191919;color:var(--bright);font-weight:700}"
        ".data-table tr.active-row{background:#2B170B;outline:1px solid var(--primary)}"
        ".data-table tr.clickable-row{cursor:pointer}.data-table tr.clickable-row:hover{background:#1C1C1C}"
        ".table-empty{padding:14px;color:#F5A65B;font-size:13px;font-weight:600;text-align:center}"
        "details.accordion{margin-top:10px;background:#151515;border:1px solid #383838;border-radius:8px;padding:8px 12px}"
        "details.accordion summary{cursor:pointer;font-weight:700;color:var(--bright);font-size:13px}"
        "details.accordion p{margin:8px 0 4px;color:var(--muted);font-size:13px}"
        ".bridge-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:12px 0}"
        "@media (max-width:760px){.bridge-grid{grid-template-columns:1fr}}"
        ".bridge-box{background:#161616;border:1px solid #3C3C3C;border-radius:10px;padding:12px}"
        ".bridge-box h3{margin:0 0 6px;font-size:15px;color:var(--bright)}"
        ".footer-bar{margin-top:24px;padding-top:14px;border-top:1px solid var(--line);font-size:12px;color:var(--muted);display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px}"
    )


def _studio_js() -> str:
    """Zero-innerHTML, zero-CDN reactive StateGraph controller for all 8 tabs & 6 SVG chart renderers."""
    return r"""(function(){
"use strict";
var NS = "http://www.w3.org/2000/svg";
var rawEl = document.getElementById("studio-data");
if(!rawEl){return;}
var DATA = JSON.parse(rawEl.textContent || "{}");
var PLANS = DATA.plans || [];
var CURVES = DATA.horizon_curves || {};
var MC = DATA.monte_carlo || [];
var TAX = DATA.tax_bridge || {};
var CATALOG = DATA.catalog || [];

var STATE = {
  tab: "summary",
  month: 6,
  view: "delta_vs_best",
  intensity: "baseline",
  target: "standard_ppo",
  hidden: {},
  sim_util: 64,
  sim_prob: 30,
  sim_reserve: 12000,
  sim_installment: true,
  sim_cap: true,
  roi_rate: 7,
  roi_fos: 1.3,
  roi_years: 10,
  search: "",
  category: "all"
};
PLANS.forEach(function(p){ if(!p.default_visible){ STATE.hidden[p.id] = true; } });

function fmt(n){ return Math.round(n).toLocaleString("en-US") + " USD"; }
function el(tag, attrs, text){
  var node = document.createElementNS(NS, tag);
  if(attrs){ Object.keys(attrs).forEach(function(k){ node.setAttribute(k, String(attrs[k])); }); }
  if(text !== undefined){ node.textContent = String(text); }
  return node;
}
function clearNode(node){ while(node && node.firstChild){ node.removeChild(node.firstChild); } }

function visiblePlans(){ return PLANS.filter(function(p){ return !STATE.hidden[p.id]; }); }
function activeCurve(){
  var key = STATE.intensity + ":" + STATE.target;
  return CURVES[key] || CURVES["baseline:standard_ppo"] || [];
}

function setTab(tid, pushHash){
  var panels = document.querySelectorAll(".tab-panel");
  var exists = false;
  panels.forEach(function(p){ if(p.getAttribute("data-panel-id") === tid){ exists = true; } });
  if(!exists){ tid = "summary"; }
  STATE.tab = tid;
  panels.forEach(function(p){
    var match = p.getAttribute("data-panel-id") === tid;
    p.classList.toggle("active", match);
  });
  document.querySelectorAll(".tab-pill").forEach(function(btn){
    var match = btn.getAttribute("data-tab-target") === tid;
    btn.classList.toggle("active", match);
    btn.setAttribute("aria-selected", match ? "true" : "false");
    btn.setAttribute("tabindex", match ? "0" : "-1");
  });
  if(pushHash && window.history && window.history.replaceState){
    window.history.replaceState(null, "", "#" + tid);
  }
}

function metricValue(row, pid){
  var rec = row.plans[pid];
  if(!rec){ return 0; }
  return rec[STATE.view] !== undefined ? rec[STATE.view] : rec.total_net;
}

function renderTrajectory(){
  var svg = document.getElementById("svg-trajectory");
  if(!svg){ return; }
  clearNode(svg);
  var curve = activeCurve();
  var vis = visiblePlans();
  var W = 760, H = 320, padL = 68, padR = 136, padT = 24, padB = 40;
  svg.appendChild(el("rect", {x:0, y:0, width:W, height:H, rx:8, fill:"#121212", stroke:"#4A4A4A", "stroke-width":1}));
  if(!curve.length || !vis.length){ return; }
  var vals = [];
  curve.forEach(function(r){ vis.forEach(function(p){ vals.push(metricValue(r, p.id)); }); });
  var minV = Math.min.apply(null, vals);
  var maxV = Math.max.apply(null, vals);
  if(minV === maxV){ maxV = minV + 1000; }
  var loY = Math.max(0, Math.floor(minV * 0.92));
  var hiY = Math.ceil(maxV * 1.08);
  var spanY = Math.max(1, hiY - loY);
  function xOf(m){ return padL + ((m - 1) / 11) * (W - padL - padR); }
  function yOf(v){ return (H - padB) - ((v - loY) / spanY) * (H - padT - padB); }

  for(var g=0; g<=4; g++){
    var gy = padT + (g / 4) * (H - padT - padB);
    var gv = hiY - (g / 4) * spanY;
    svg.appendChild(el("line", {x1:padL, y1:gy.toFixed(1), x2:(W - padR), y2:gy.toFixed(1), stroke:"#4A4A4A", "stroke-width":1, "stroke-dasharray":"3,3"}));
    svg.appendChild(el("text", {x:(padL - 8), y:(gy + 4).toFixed(1), fill:"#BDBDBD", "font-size":10, "text-anchor":"end"}, Math.round(gv).toLocaleString("en-US")));
  }

  // Shaded gap between first two visible plans when >= 2 visible.
  if(vis.length >= 2){
    var p0 = vis[0], p1 = vis[1];
    var pts = [];
    curve.forEach(function(r){ pts.push(xOf(r.month).toFixed(1) + "," + yOf(metricValue(r, p0.id)).toFixed(1)); });
    for(var j=curve.length - 1; j>=0; j--){
      var r2 = curve[j];
      pts.push(xOf(r2.month).toFixed(1) + "," + yOf(metricValue(r2, p1.id)).toFixed(1));
    }
    svg.appendChild(el("polygon", {points:pts.join(" "), fill:"rgba(244,66,0,0.14)", stroke:"none"}));
  }

  // Vertical cursor at active month K.
  var cx = xOf(STATE.month);
  svg.appendChild(el("line", {x1:cx.toFixed(1), y1:padT, x2:cx.toFixed(1), y2:(H - padB), stroke:"#F5A65B", "stroke-width":1.6, "stroke-dasharray":"4,3"}));

  // Hidden plans recede as faint dashed tracks.
  PLANS.forEach(function(p){
    if(!STATE.hidden[p.id]){ return; }
    var d = curve.map(function(r, idx){
      var val = Math.max(loY, Math.min(hiY, metricValue(r, p.id)));
      return (idx === 0 ? "M" : "L") + xOf(r.month).toFixed(1) + "," + yOf(val).toFixed(1);
    }).join(" ");
    svg.appendChild(el("path", {d:d, fill:"none", stroke:"#525252", "stroke-width":1, "stroke-dasharray":"2,4", opacity:0.55}));
  });

  // Visible lines + anti-overlap end labels.
  var endLabels = [];
  vis.forEach(function(p){
    var d = curve.map(function(r, idx){
      return (idx === 0 ? "M" : "L") + xOf(r.month).toFixed(1) + "," + yOf(metricValue(r, p.id)).toFixed(1);
    }).join(" ");
    svg.appendChild(el("path", {d:d, fill:"none", stroke:p.color, "stroke-width":2.6}));
    var curRow = curve[STATE.month - 1];
    if(curRow){
      svg.appendChild(el("circle", {cx:cx.toFixed(1), cy:yOf(metricValue(curRow, p.id)).toFixed(1), r:4.5, fill:p.color, stroke:"#FFFFFF", "stroke-width":1.2}));
    }
    var lastRow = curve[curve.length - 1];
    endLabels.push({y:yOf(metricValue(lastRow, p.id)), color:p.color, text:p.name.replace("Tier-", "")});
  });
  endLabels.sort(function(a, b){ return a.y - b.y; });
  for(var k=1; k<endLabels.length; k++){
    if(endLabels[k].y - endLabels[k - 1].y < 14){ endLabels[k].y = endLabels[k - 1].y + 14; }
  }
  endLabels.forEach(function(lb){
    svg.appendChild(el("text", {x:(W - padR + 8), y:Math.min(H - padB, lb.y + 4).toFixed(1), fill:lb.color, "font-size":10, "font-weight":700}, lb.text));
  });

  // Clickable month axis markers.
  curve.forEach(function(r){
    var mx = xOf(r.month);
    var hit = el("rect", {x:(mx - 16).toFixed(1), y:padT, width:32, height:(H - padT - padB + 22), fill:"transparent", "data-click-month":r.month});
    hit.addEventListener("click", function(){ setMonth(r.month); });
    svg.appendChild(hit);
    svg.appendChild(el("text", {x:mx.toFixed(1), y:(H - 14), fill:(r.month === STATE.month ? "#F5A65B" : "#BDBDBD"), "font-size":11, "font-weight":(r.month === STATE.month ? 700 : 400), "text-anchor":"middle"}, "M" + r.month));
  });
}

function renderRankBars(){
  var svg = document.getElementById("svg-rank-bars");
  if(!svg){ return; }
  clearNode(svg);
  var curve = activeCurve();
  var row = curve[STATE.month - 1];
  svg.appendChild(el("rect", {x:0, y:0, width:380, height:320, rx:8, fill:"#121212", stroke:"#4A4A4A", "stroke-width":1}));
  if(!row){ return; }
  var sorted = PLANS.slice().sort(function(a, b){ return row.plans[a.id].total_net - row.plans[b.id].total_net; });
  var maxVal = Math.max.apply(null, sorted.map(function(p){ return row.plans[p.id].total_net; }));
  sorted.forEach(function(p, idx){
    var y = 24 + idx * 46;
    var rec = row.plans[p.id];
    var isHidden = !!STATE.hidden[p.id];
    var w = Math.max(12, (rec.total_net / Math.max(1, maxVal)) * 220);
    var grp = el("g", {opacity:(isHidden ? 0.38 : 1.0)});
    grp.addEventListener("click", function(){ togglePlan(p.id); });
    grp.appendChild(el("text", {x:12, y:(y + 12), fill:(isHidden ? "#FF7B7B" : "#EFEFEF"), "font-size":11, "font-weight":700}, (idx + 1) + ". " + p.name));
    grp.appendChild(el("rect", {x:12, y:(y + 18), width:w.toFixed(1), height:14, rx:4, fill:p.color, stroke:"#777777", "stroke-width":1}));
    grp.appendChild(el("text", {x:(w + 18).toFixed(1), y:(y + 29), fill:"#FFFFFF", "font-size":11}, fmt(rec.total_net)));
    svg.appendChild(grp);
  });
}

function renderGauge(){
  var svg = document.getElementById("svg-runway-gauge");
  if(!svg){ return; }
  clearNode(svg);
  var maxCap = TAX.reserve_contribution_cap || 9000;
  var safeCap = STATE.target === "employer_hdhp" ? maxCap : Math.round((maxCap / 12) * STATE.month);
  var excess = Math.max(0, maxCap - safeCap);
  var W = 760, H = 96;
  svg.appendChild(el("rect", {x:0, y:0, width:W, height:H, rx:8, fill:"#121212", stroke:"#4A4A4A", "stroke-width":1}));
  var safeW = (safeCap / maxCap) * 680;
  svg.appendChild(el("rect", {x:40, y:34, width:680, height:24, rx:6, fill:"#1C1C1C", stroke:"#5A5A5A", "stroke-width":1}));
  svg.appendChild(el("rect", {x:40, y:34, width:safeW.toFixed(1), height:24, rx:6, fill:"#7CC98B", stroke:"#9EE0AA", "stroke-width":1}));
  if(excess > 0){
    svg.appendChild(el("rect", {x:(40 + safeW).toFixed(1), y:34, width:(680 - safeW).toFixed(1), height:24, rx:4, fill:"rgba(255,92,92,0.35)", stroke:"#FF7B7B", "stroke-width":1, "stroke-dasharray":"4,3"}));
  }
  svg.appendChild(el("text", {x:40, y:24, fill:"#EFEFEF", "font-size":12, "font-weight":700}, "Safe Reserve Contribution Window (K=" + STATE.month + "m): " + fmt(safeCap) + (excess > 0 ? " | Excess Risk if Front-Loaded: " + fmt(excess) : " | Full Annual Cap Preserved")));
  svg.appendChild(el("text", {x:40, y:78, fill:"#BDBDBD", "font-size":11}, "0 USD"));
  svg.appendChild(el("text", {x:720, y:78, fill:"#BDBDBD", "font-size":11, "text-anchor":"end"}, fmt(maxCap)));
}

function renderMcGrouped(){
  var svg = document.getElementById("svg-mc-grouped");
  if(!svg){ return; }
  clearNode(svg);
  var utilFactor = STATE.sim_util / 64.0;
  var shockFactor = 1.0 + (STATE.sim_prob - 30) * 0.004;
  var instAdj = STATE.sim_installment ? -950 : 0;
  var capAdj = STATE.sim_cap ? -Math.min(1800, STATE.sim_reserve * 0.08) : 0;
  svg.appendChild(el("rect", {x:0, y:0, width:760, height:270, rx:8, fill:"#121212", stroke:"#4A4A4A", "stroke-width":1}));
  var adjusted = MC.map(function(m){
    var mean = Math.round(m.annual_premium + (m.mean - m.annual_premium) * utilFactor * shockFactor + instAdj + capAdj);
    var p95 = Math.round(m.annual_premium + (m.p95 - m.annual_premium) * utilFactor * shockFactor + instAdj + capAdj);
    return {id:m.id, name:m.name.replace("Tier-", ""), mean:Math.max(4000, mean), p95:Math.max(5000, p95), color:m.color};
  });
  var maxV = Math.max.apply(null, adjusted.map(function(a){ return a.p95; })) * 1.1;
  var slot = 680 / Math.max(1, adjusted.length);
  adjusted.forEach(function(a, idx){
    var x = 52 + idx * slot;
    var hMean = (a.mean / maxV) * 185;
    var h95 = (a.p95 / maxV) * 185;
    svg.appendChild(el("rect", {x:x.toFixed(1), y:(220 - hMean).toFixed(1), width:26, height:hMean.toFixed(1), rx:3, fill:"#7CC98B", stroke:"#888888", "stroke-width":1}));
    svg.appendChild(el("rect", {x:(x + 30).toFixed(1), y:(220 - h95).toFixed(1), width:26, height:h95.toFixed(1), rx:3, fill:"#F44200", stroke:"#888888", "stroke-width":1}));
    svg.appendChild(el("text", {x:(x + 28).toFixed(1), y:242, fill:"#EFEFEF", "font-size":10, "text-anchor":"middle"}, a.name.slice(0, 12)));
    svg.appendChild(el("text", {x:(x + 13).toFixed(1), y:(214 - hMean).toFixed(1), fill:"#7CC98B", "font-size":9, "text-anchor":"middle"}, Math.round(a.mean / 1000) + "k"));
    svg.appendChild(el("text", {x:(x + 43).toFixed(1), y:(214 - h95).toFixed(1), fill:"#FF8B5E", "font-size":9, "text-anchor":"middle"}, Math.round(a.p95 / 1000) + "k"));
  });
  var tbody = document.querySelector("#tbl-mc tbody");
  if(tbody){
    clearNode(tbody);
    adjusted.forEach(function(a){
      var tr = document.createElement("tr");
      [a.name, fmt(a.mean * 0.84), fmt(a.mean), fmt(a.p95)].forEach(function(val){
        var td = document.createElement("td");
        td.textContent = val;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }
}

function renderBridge(){
  var svg = document.getElementById("svg-tax-bridge");
  if(!svg){ return; }
  clearNode(svg);
  var effRate = (STATE.roi_rate / 100.0) / Math.max(1.0, STATE.roi_fos);
  var comp = Math.round(9000 * Math.pow(1 + effRate, STATE.roi_years));
  var fedStd = TAX.federal_standard || 33200;
  var stateStd = TAX.state_standard || 12150;
  var stateItemized = Math.round(stateStd + 3800 + (STATE.month * 210));
  svg.appendChild(el("rect", {x:0, y:0, width:760, height:150, rx:8, fill:"#121212", stroke:"#4A4A4A", "stroke-width":1}));
  var rows = [
    {label:"Federal Standard Floor", val:fedStd, fill:"#7AB3F0"},
    {label:"State Standard Floor", val:stateStd, fill:"#F5A65B"},
    {label:"State Itemized (w/ Reserve Bridge)", val:stateItemized, fill:"#7CC98B"}
  ];
  rows.forEach(function(r, idx){
    var y = 20 + idx * 42;
    var w = Math.min(420, (r.val / 38000) * 420);
    svg.appendChild(el("text", {x:16, y:(y + 16), fill:"#EFEFEF", "font-size":12}, r.label));
    svg.appendChild(el("rect", {x:250, y:(y + 2), width:w.toFixed(1), height:20, rx:4, fill:r.fill, stroke:"#888888", "stroke-width":1}));
    svg.appendChild(el("text", {x:(258 + w).toFixed(1), y:(y + 16), fill:"#FFFFFF", "font-size":12, "font-weight":700}, fmt(r.val)));
  });
  var out = document.getElementById("roi-breakeven-summary");
  if(out){
    out.textContent = "Effective Haircut Return (" + STATE.roi_rate + "% / FoS " + STATE.roi_fos + " = " + (effRate * 100).toFixed(2) + "%/yr) over " + STATE.roi_years + "y -> Projected Reserve Value: " + fmt(comp);
  }
}

function renderCatalogFilter(){
  var q = STATE.search.trim().toLowerCase();
  var cat = STATE.category;
  var rows = document.querySelectorAll("#tbl-catalog tbody tr");
  var shown = 0;
  rows.forEach(function(tr){
    var txt = (tr.getAttribute("data-search-text") || "").toLowerCase();
    var rcat = tr.getAttribute("data-category") || "";
    var ok = (!q || txt.indexOf(q) !== -1) && (cat === "all" || rcat === cat);
    tr.hidden = !ok;
    if(ok){ shown += 1; }
  });
  var empty = document.getElementById("tbl-catalog-empty");
  if(empty){ empty.hidden = shown > 0; }
  var cnt = document.getElementById("catalog-count-out");
  if(cnt){ cnt.textContent = shown + " / " + CATALOG.length + " rows matching"; }
}

function updateKpisAndTables(){
  var curve = activeCurve();
  var row = curve[STATE.month - 1];
  if(!row){ return; }
  var vis = visiblePlans();
  var sortedVis = vis.slice().sort(function(a, b){ return row.plans[a.id].total_net - row.plans[b.id].total_net; });
  var sortedAll = PLANS.slice().sort(function(a, b){ return row.plans[a.id].total_net - row.plans[b.id].total_net; });
  var bestVis = sortedVis[0];
  var bestAll = sortedAll[0];
  var map = {
    "winner_vis": bestVis ? bestVis.name : "-",
    "winner_vis_sub": bestVis ? fmt(row.plans[bestVis.id].total_net) + " at M" + STATE.month : "",
    "winner_all": bestAll ? bestAll.name : "-",
    "winner_all_sub": bestAll ? fmt(row.plans[bestAll.id].total_net) + " (all 6 options)" : "",
    "horizon_k": "Month " + STATE.month + " / 12",
    "horizon_k_sub": STATE.intensity + " util · " + STATE.target,
    "visible_cnt": vis.length + " / " + PLANS.length + " active",
    "visible_cnt_sub": (PLANS.length - vis.length) + " crossed out"
  };
  Object.keys(map).forEach(function(k){
    var vEl = document.querySelector('[data-kpi-val="' + k + '"]');
    if(vEl){ vEl.textContent = map[k]; }
    var sEl = document.querySelector('[data-kpi-sub="' + k.replace("_sub", "") + '"]');
    if(k.slice(-4) === "_sub" && sEl){ sEl.textContent = map[k]; }
  });
  document.querySelectorAll("#tbl-roi-horizon tbody tr").forEach(function(tr){
    tr.classList.toggle("active-row", Number(tr.getAttribute("data-month")) === STATE.month);
  });
  document.querySelectorAll('[data-tick-bind="month"]').forEach(function(b){
    b.classList.toggle("active", Number(b.getAttribute("data-tick-val")) === STATE.month);
  });
  var mOut = document.querySelector('[data-out-for="month"]');
  if(mOut){ mOut.textContent = "Month " + STATE.month; }
  var mInp = document.getElementById("ctrl-month");
  if(mInp){ mInp.value = String(STATE.month); }
}

function setMonth(m){
  STATE.month = Math.max(1, Math.min(12, Number(m) || 1));
  updateAll();
}

function togglePlan(pid){
  var toast = document.getElementById("plan-chips-guard-toast");
  var isHidden = !!STATE.hidden[pid];
  if(!isHidden && visiblePlans().length <= 1){
    if(toast){ toast.textContent = "Guard: At least 1 option must remain active to preserve chart scale."; }
    return;
  }
  if(isHidden){ delete STATE.hidden[pid]; } else { STATE.hidden[pid] = true; }
  if(toast){ toast.textContent = ""; }
  syncChips();
  updateAll();
}

function syncChips(){
  document.querySelectorAll("[data-chip-plan]").forEach(function(btn){
    var pid = btn.getAttribute("data-chip-plan");
    var isHidden = !!STATE.hidden[pid];
    btn.classList.toggle("crossed-out", isHidden);
    btn.setAttribute("aria-pressed", isHidden ? "false" : "true");
  });
}

function applyPreset(preset){
  var toast = document.getElementById("plan-chips-guard-toast");
  if(toast){ toast.textContent = ""; }
  STATE.hidden = {};
  if(preset === "core"){
    PLANS.forEach(function(p){ if(!p.default_visible){ STATE.hidden[p.id] = true; } });
  } else if(preset === "direct"){
    PLANS.forEach(function(p){ if(p.group !== "direct"){ STATE.hidden[p.id] = true; } });
  } else if(preset === "reset"){
    STATE.month = 6;
    STATE.view = "delta_vs_best";
    STATE.intensity = "baseline";
    STATE.target = "standard_ppo";
    PLANS.forEach(function(p){ if(!p.default_visible){ STATE.hidden[p.id] = true; } });
  }
  syncChips();
  updateAll();
}

function updateAll(){
  updateKpisAndTables();
  renderTrajectory();
  renderRankBars();
  renderGauge();
  renderMcGrouped();
  renderBridge();
  renderCatalogFilter();
}

// Wire tab buttons & data-goto links.
document.querySelectorAll(".tab-pill").forEach(function(btn){
  btn.addEventListener("click", function(){ setTab(btn.getAttribute("data-tab-target"), true); });
});
document.querySelectorAll("[data-goto]").forEach(function(btn){
  btn.addEventListener("click", function(){ setTab(btn.getAttribute("data-goto"), true); });
});
document.querySelectorAll("[data-tick-bind]").forEach(function(btn){
  btn.addEventListener("click", function(){
    if(btn.getAttribute("data-tick-bind") === "month"){ setMonth(btn.getAttribute("data-tick-val")); }
  });
});
document.querySelectorAll("[data-seg-bind]").forEach(function(btn){
  btn.addEventListener("click", function(){
    var k = btn.getAttribute("data-seg-bind");
    var v = btn.getAttribute("data-seg-val");
    STATE[k] = v;
    document.querySelectorAll('[data-seg-bind="' + k + '"]').forEach(function(s){
      var act = s.getAttribute("data-seg-val") === v;
      s.classList.toggle("active", act);
      s.setAttribute("aria-pressed", act ? "true" : "false");
    });
    updateAll();
  });
});
document.querySelectorAll("[data-chip-plan]").forEach(function(btn){
  btn.addEventListener("click", function(){ togglePlan(btn.getAttribute("data-chip-plan")); });
});
document.querySelectorAll("[data-chip-preset]").forEach(function(btn){
  btn.addEventListener("click", function(){ applyPreset(btn.getAttribute("data-chip-preset")); });
});
document.querySelectorAll("[data-bind]").forEach(function(inp){
  var k = inp.getAttribute("data-bind");
  var ev = (inp.type === "checkbox" || inp.tagName === "SELECT") ? "change" : "input";
  inp.addEventListener(ev, function(){
    if(inp.type === "checkbox"){
      STATE[k] = !!inp.checked;
    } else if(inp.type === "range" || inp.type === "number"){
      var num = Number(inp.value);
      if(!Number.isFinite(num)){ num = 0; }
      STATE[k] = num;
      var o = document.querySelector('[data-out-for="' + k + '"]');
      if(o){ o.textContent = String(num) + (k === "sim_prob" || k === "roi_rate" ? "%" : (k === "month" ? "m" : "")); }
    } else {
      STATE[k] = String(inp.value || "");
    }
    updateAll();
  });
});
document.querySelectorAll("#tbl-roi-horizon tbody tr").forEach(function(tr){
  tr.addEventListener("click", function(){ setMonth(tr.getAttribute("data-month")); });
});

var initialHash = (window.location.hash || "").replace(/^#/, "");
setTab(initialHash || "summary", false);
syncChips();
updateAll();
}());
"""


class ArtifactEngine(FlowComponentBase):
    """Canonical LoggableBase interactive 8-tab studio renderer with atomic output & 1:1 Markdown parity."""

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        registry: ComponentRegistry | None = None,
        jsonl_path: Path | None = None,
    ) -> None:
        super().__init__("ArtifactEngine", config=config, registry=registry, jsonl_path=jsonl_path)
        self._jsonl_path = jsonl_path
        self.component_registry: ArtifactComponentRegistry | None = None
        self.sanitizer: ArtifactSanitizer | None = None
        self.scanner: CleanRoomLeakScanner | None = None
        self.synthetic: SyntheticShowcaseGenerator | None = None

    def initialize(self) -> None:
        stack = ExitStack()
        self.add_cleanup(stack.close)
        self.component_registry = ArtifactComponentRegistry(self.registry)
        register_default_components(self.component_registry, config=self.config, jsonl_path=self._jsonl_path)
        self.component_registry.seal()
        stack.callback(self.component_registry.shutdown_all)

        self.sanitizer = ArtifactSanitizer("ArtifactSanitizer", config=self.config, registry=self.registry, jsonl_path=self._jsonl_path)
        if not self.sanitizer.safe_initialize():
            raise ArtifactInitError("ART_REFUSE_INIT_FAILED", component_id="ArtifactSanitizer")
        stack.callback(self.sanitizer.safe_shutdown)

        self.scanner = CleanRoomLeakScanner("CleanRoomLeakScanner", config=self.config.get("cleanroom") or {}, registry=self.registry, jsonl_path=self._jsonl_path)
        if not self.scanner.safe_initialize():
            raise ArtifactInitError("ART_REFUSE_INIT_FAILED", component_id="CleanRoomLeakScanner")
        stack.callback(self.scanner.safe_shutdown)

        self.synthetic = SyntheticShowcaseGenerator("SyntheticShowcaseGenerator", config=self.config, registry=self.registry, jsonl_path=self._jsonl_path)
        if not self.synthetic.safe_initialize():
            raise ArtifactInitError("ART_REFUSE_INIT_FAILED", component_id="SyntheticShowcaseGenerator")
        stack.callback(self.synthetic.safe_shutdown)

        self.log_event("artifact.config.resolved", config_digest=self._config_digest, components=len(self.component_registry.list_component_ids()))

    def _comp(self, cid: str):
        assert self.component_registry is not None
        return self.component_registry.resolve(cid)

    def render_studio_document(self, studio_input: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
        """Render standalone zero-CDN HTML + 1:1 Mirror-Parity Markdown + receipt dict."""
        assert self.sanitizer is not None and self.scanner is not None
        ctx = FlowContext()
        with self.span("engine.render_studio"):
            self.scanner.scan_payload(studio_input, pointer="studio_input")
            meta = studio_input["meta"]
            plans = studio_input["plans"]
            curves = studio_input["horizon_curves"]["baseline:standard_ppo"]
            wf = studio_input["waterfall"]
            mc = studio_input["monte_carlo"]
            catalog = studio_input["catalog"]
            rep = studio_input["reputation"]

            tabs_spec = [
                {"id": "summary", "label": "01 · Summary", "hue": "primary"},
                {"id": "plans", "label": "02 · Option Matrix", "hue": "be"},
                {"id": "sim", "label": "03 · Monte Carlo", "hue": "me"},
                {"id": "roi", "label": "04 · Reserve & Tax Bridge", "hue": "fe"},
                {"id": "risk", "label": "05 · Cashflow & Risk", "hue": "ai"},
                {"id": "measured", "label": "06 · Telemetry Ledger", "hue": "be"},
                {"id": "sources", "label": "07 · Provenance & Schema", "hue": "fe"},
                {"id": "reputation", "label": "08 · Benchmarks", "hue": "me"},
            ]

            hero = Node(
                "header",
                {"class": "hero"},
                (
                    Node("div", {"class": "capsule"}, (str(meta["capsule"]),)),
                    Node("h1", {}, (str(meta["h1"]),)),
                    Node("p", {}, (str(meta["lead"]),)),
                    Node("div", {"class": "tag-row"}, tuple(Node("span", {"class": "tag-pill"}, (str(t),)) for t in meta["tags"])),
                ),
            )
            tab_nav = self._comp("tabs").render(ctx, {"id": "studio-tabs", "tabs": tabs_spec, "active_tab": "summary"})

            # --- Tab 1: Summary & Interactive Horizon Simulator ---
            kpi_strip = self._comp("kpi_strip").render(ctx, {
                "id": "summary-kpis",
                "items": [
                    {"kpi_key": "winner_vis", "label": "Active Selection #1", "value": plans[0]["name"], "sub": "Month 6", "hue": "primary"},
                    {"kpi_key": "winner_all", "label": "Global Best (All 6)", "value": plans[0]["name"], "sub": "Dynamic rank", "hue": "be"},
                    {"kpi_key": "horizon_k", "label": "Transition Horizon", "value": "Month 6 / 12", "sub": "Baseline", "hue": "me"},
                    {"kpi_key": "visible_cnt", "label": "Active Series", "value": "4 / 6 active", "sub": "2 crossed out", "hue": "fe"},
                ],
            })
            month_slider = self._comp("form_field").render(ctx, {
                "id": "ctrl-month",
                "field_type": "range",
                "label": "Generic Role-Transition Horizon (K = 1..12 Months)",
                "bind_key": "month",
                "min": 1,
                "max": 12,
                "step": 1,
                "value": 6,
                "output_suffix": "m",
                "ticks": [{"value": m, "label": f"M{m}"} for m in range(1, 13)],
            })
            view_seg = self._comp("button_group").render(ctx, {
                "id": "ctrl-view-mode",
                "label": "Trajectory Metric",
                "bind_key": "view",
                "active_value": "delta_vs_best",
                "buttons": [
                    {"value": "delta_vs_best", "label": "Delta vs #1"},
                    {"value": "total_net", "label": "Annual Net Total"},
                    {"value": "sunk_oop", "label": "Pre-Transition Sunk OOP"},
                    {"value": "tail_p95", "label": "Top 5% Tail Year"},
                ],
            })
            sel_intensity = self._comp("form_field").render(ctx, {
                "id": "ctrl-intensity",
                "field_type": "select",
                "label": "Utilization Intensity",
                "bind_key": "intensity",
                "value": "baseline",
                "options": [
                    {"value": "low", "label": "Low Utilization (0.68x)"},
                    {"value": "baseline", "label": "Baseline Utilization (1.00x)"},
                    {"value": "high", "label": "High Utilization (1.38x)"},
                ],
            })
            sel_target = self._comp("form_field").render(ctx, {
                "id": "ctrl-target",
                "field_type": "select",
                "label": "Post-Transition Coverage Type",
                "bind_key": "target",
                "value": "standard_ppo",
                "options": [
                    {"value": "standard_ppo", "label": "Standard Employer PPO (Prorated Reserve)"},
                    {"value": "employer_hdhp", "label": "Employer HDHP + Matching (Full Reserve Continuity)"},
                ],
            })
            chip_set = self._comp("chip_set").render(ctx, {
                "id": "plan-chips",
                "min_selected": 1,
                "chips": [
                    {"id": p["id"], "label": p["name"], "hue": p["hue"], "group": p["group"], "visible": p["default_visible"]}
                    for p in plans
                ],
                "presets": [
                    {"id": "core", "label": "Core 4"},
                    {"id": "all", "label": "All 6"},
                    {"id": "direct", "label": "Direct Only"},
                    {"id": "reset", "label": "Reset Defaults"},
                ],
            })
            traj_svg = self._comp("svg_chart").render(ctx, {
                "id": "svg-trajectory",
                "chart_kind": "trajectory",
                "diagram_id": "diag-horizon-trajectory",
                "aria_label": "12-month horizon cost trajectory across synthetic options",
                "caption": "Click any month column (M1..M12) to jump directly; shaded band highlights top-2 spread.",
                "view_box": "0 0 760 320",
            })
            rank_svg = self._comp("svg_chart").render(ctx, {
                "id": "svg-rank-bars",
                "chart_kind": "ranked_bar",
                "diagram_id": "diag-ranked-bars",
                "aria_label": "Ranked horizontal cost bars at selected transition month",
                "caption": "Click any ranked bar row to toggle cross-out visibility.",
                "view_box": "0 0 380 320",
            })
            gauge_svg = self._comp("svg_chart").render(ctx, {
                "id": "svg-runway-gauge",
                "chart_kind": "runway_gauge",
                "diagram_id": "diag-runway-gauge",
                "aria_label": "Safe reserve contribution window gauge",
                "caption": "Updates live with Transition Month K and Post-Transition Coverage Type.",
                "view_box": "0 0 760 96",
            })
            goto_bar = self._comp("button_group").render(ctx, {
                "id": "summary-goto",
                "kind": "goto",
                "buttons": [
                    {"label": "Inspect 12-Month Synced Table (Tab 04)", "goto": "roi"},
                    {"label": "Run Monte Carlo Sliders (Tab 03)", "goto": "sim"},
                    {"label": "Search Synthetic Ledger (Tab 06)", "goto": "measured"},
                ],
            })
            sim_card = self._comp("card").render(ctx, {
                "id": "card-horizon-sim",
                "eyebrow": "INTERACTIVE HORIZON STUDIO",
                "title": "Career-Transition Horizon Simulator (Synced Across Tabs)",
                "body": "Adjust the slider, switch scenarios, click chart months, or cross out competing tiers. The empty-selection guard prevents hiding the last active option.",
                "hue": "primary",
                "children_nodes": (
                    month_slider,
                    Node("div", {"class": "ctrl-grid"}, (sel_intensity, sel_target)),
                    view_seg,
                    chip_set,
                    Node("div", {"class": "chart-grid"}, (traj_svg, rank_svg)),
                    gauge_svg,
                    goto_bar,
                ),
            })
            panel_summary = Node("section", {"id": "panel-summary", "class": "tab-panel active", "role": "tabpanel", "data-panel-id": "summary"}, (kpi_strip, sim_card))

            # --- Tab 2: Option Matrix ---
            plans_tbl = self._comp("table").render(ctx, {
                "id": "tbl-plans",
                "headers": ("Option", "Group", "Monthly Premium", "Deductible (Ind/Fam)", "OOPM (Ind/Fam)", "Coinsurance", "Visit Copay", "Reserve Eligible", "Network"),
                "rows": [
                    {
                        "data-plan-id": p["id"],
                        "cells": (
                            p["name"], p["group"], f"{p['monthly_premium']:,} USD",
                            f"{p['deductible_ind']:,} / {p['deductible_fam']:,}",
                            f"{p['oopm_ind']:,} / {p['oopm_fam']:,}",
                            f"{p['coinsurance_pct']}%", f"{p['copay_visit']} USD",
                            "Yes" if p["reserve_eligible"] else "No", p["network_tier"],
                        ),
                    }
                    for p in plans
                ],
            })
            panel_plans = Node(
                "section",
                {"id": "panel-plans", "class": "tab-panel", "role": "tabpanel", "data-panel-id": "plans"},
                (
                    self._comp("card").render(ctx, {
                        "id": "card-plan-matrix",
                        "eyebrow": "SYNTHETIC SPECIFICATION MATRIX",
                        "title": "Six Synthetic Coverage Tiers (Zero Private Carrier Data)",
                        "body": "All premiums, deductibles, and out-of-pocket limits are freshly generated from seed parameters.",
                        "hue": "be",
                        "children_nodes": (plans_tbl,),
                        "details": {
                            "summary": "Show Embedded vs Aggregate Limit Modeling Notes",
                            "paragraphs": (
                                "Synthetic plans separate individual vs family caps explicitly so single-member utilization cannot distort household aggregates.",
                                "Pre-deductible copays apply strictly to eligible office visits; pure HDHP tiers apply full allowed rate until deductible saturation.",
                            ),
                        },
                    }),
                ),
            )

            # --- Tab 3: Monte Carlo Sensitivity ---
            sl_util = self._comp("form_field").render(ctx, {
                "id": "ctrl-sim-util",
                "field_type": "range",
                "label": "Annual Rehabilitation / Visit Volume",
                "bind_key": "sim_util",
                "min": 20, "max": 120, "step": 2, "value": 64,
            })
            sl_prob = self._comp("form_field").render(ctx, {
                "id": "ctrl-sim-prob",
                "field_type": "range",
                "label": "Major Event Probability (%)",
                "bind_key": "sim_prob",
                "min": 0, "max": 60, "step": 5, "value": 30, "output_suffix": "%",
            })
            num_res = self._comp("form_field").render(ctx, {
                "id": "ctrl-sim-reserve",
                "field_type": "number",
                "label": "Opening Reserve Balance (USD)",
                "bind_key": "sim_reserve",
                "min": 0, "max": 100000, "step": 500, "value": 12000,
            })
            chk_inst = self._comp("form_field").render(ctx, {
                "id": "ctrl-sim-inst",
                "field_type": "checkbox",
                "label": "Enable 0% 18-Month Provider Installment Smoothing",
                "bind_key": "sim_installment",
                "checked": True,
            })
            chk_cap = self._comp("form_field").render(ctx, {
                "id": "ctrl-sim-cap",
                "field_type": "checkbox",
                "label": "Apply Reserve Buffer Contribution Credit",
                "bind_key": "sim_cap",
                "checked": True,
            })
            mc_svg = self._comp("svg_chart").render(ctx, {
                "id": "svg-mc-grouped",
                "chart_kind": "grouped_bar",
                "diagram_id": "diag-mc-grouped",
                "aria_label": "Synthetic Monte Carlo Mean vs P95 cost comparison",
                "caption": "Green = Expected Mean Total; Orange = Top 5% Tail (P95). Recalculates live on input changes.",
                "view_box": "0 0 760 270",
            })
            wf_svg = self._comp("svg_chart").render(ctx, {
                "id": "svg-waterfall",
                "chart_kind": "waterfall",
                "diagram_id": "diag-waterfall",
                "aria_label": "Waterfall cost breakdown proving base plus deltas equals total",
                "caption": f"Exact additive waterfall invariant: {wf['base']:,} + sum(deltas) = {wf['total']:,} USD.",
                "view_box": "0 0 760 280",
                "initial_svg_nodes": _build_initial_waterfall_svg(wf),
            })
            mc_tbl = self._comp("table").render(ctx, {
                "id": "tbl-mc",
                "headers": ("Option", "P10 (Low Year)", "Expected Mean", "P95 (Tail Year)"),
                "rows": [
                    (m["name"], f"{m['p10']:,} USD", f"{m['mean']:,} USD", f"{m['p95']:,} USD")
                    for m in mc
                ],
            })
            panel_sim = Node(
                "section",
                {"id": "panel-sim", "class": "tab-panel", "role": "tabpanel", "data-panel-id": "sim"},
                (
                    self._comp("card").render(ctx, {
                        "id": "card-mc-controls",
                        "eyebrow": "STOCHASTIC SENSITIVITY",
                        "title": "Interactive Monte Carlo & Waterfall Studio",
                        "body": "Exercises range sliders, numeric input with NaN clamping, checkbox toggles, reactive SVG grouped bars, and additive waterfall breakdown.",
                        "hue": "me",
                        "children_nodes": (
                            Node("div", {"class": "ctrl-grid"}, (sl_util, sl_prob, num_res, chk_inst, chk_cap)),
                            mc_svg,
                            mc_tbl,
                            wf_svg,
                        ),
                    }),
                ),
            )

            # --- Tab 4: Reserve & Tax Bridge ---
            sl_rate = self._comp("form_field").render(ctx, {
                "id": "ctrl-roi-rate",
                "field_type": "range",
                "label": "Assumed Nominal Return (%)",
                "bind_key": "roi_rate",
                "min": 2, "max": 14, "step": 1, "value": 7, "output_suffix": "%",
            })
            sel_fos = self._comp("form_field").render(ctx, {
                "id": "ctrl-roi-fos",
                "field_type": "select",
                "label": "Safety Margin Haircut (FoS)",
                "bind_key": "roi_fos",
                "value": "1.3",
                "options": [
                    {"value": "1.0", "label": "1.0x (Raw)"},
                    {"value": "1.2", "label": "1.2x (Moderate)"},
                    {"value": "1.3", "label": "1.3x (Conservative Default)"},
                    {"value": "1.5", "label": "1.5x (Stress)"},
                ],
            })
            sel_yrs = self._comp("form_field").render(ctx, {
                "id": "ctrl-roi-years",
                "field_type": "select",
                "label": "Compounding Horizon",
                "bind_key": "roi_years",
                "value": "10",
                "options": [
                    {"value": "5", "label": "5 Years"},
                    {"value": "10", "label": "10 Years"},
                    {"value": "15", "label": "15 Years"},
                ],
            })
            bridge_svg = self._comp("svg_chart").render(ctx, {
                "id": "svg-tax-bridge",
                "chart_kind": "bridge_threshold",
                "diagram_id": "diag-tax-bridge",
                "aria_label": "Federal vs State deduction bridge threshold chart",
                "caption": "Illustrates how a lower state standard deduction allows independent itemized credit above the AGI threshold.",
                "view_box": "0 0 760 150",
            })
            roi_tbl = self._comp("table").render(ctx, {
                "id": "tbl-roi-horizon",
                "headers": ("Month K", "Tier-Alpha Net", "Tier-Beta Net", "Tier-Gamma Net", "Tier-Delta Net", "Safe Reserve Cap"),
                "rows": [
                    {
                        "data-month": str(r["month"]),
                        "class": "clickable-row" + (" active-row" if r["month"] == 6 else ""),
                        "cells": (
                            f"Month {r['month']}",
                            f"{r['plans']['plan_a']['total_net']:,} USD",
                            f"{r['plans']['plan_b']['total_net']:,} USD",
                            f"{r['plans']['plan_c']['total_net']:,} USD",
                            f"{r['plans']['plan_d']['total_net']:,} USD",
                            f"{r['plans']['plan_b']['safe_cap']:,} USD",
                        ),
                    }
                    for r in curves
                ],
            })
            panel_roi = Node(
                "section",
                {"id": "panel-roi", "class": "tab-panel", "role": "tabpanel", "data-panel-id": "roi"},
                (
                    self._comp("card").render(ctx, {
                        "id": "card-roi-bridge",
                        "eyebrow": "RESERVE COMPOUNDING & TAX BRIDGE",
                        "title": "Equal-Budget Break-Even & Cross-Tab Synced 12-Month Table",
                        "body": "Clicking any month row below syncs directly back to the Tab 01 horizon slider and trajectory cursor.",
                        "hue": "fe",
                        "children_nodes": (
                            Node("div", {"class": "ctrl-grid"}, (sl_rate, sel_fos, sel_yrs)),
                            Node("div", {"id": "roi-breakeven-summary", "class": "callout"}, ("Effective return summary loading...",)),
                            bridge_svg,
                            roi_tbl,
                        ),
                        "details": {
                            "summary": "Show Tax-Bridge Filing Checklist (Synthetic Reference)",
                            "paragraphs": (
                                "1. Verify federal standard deduction vs itemized floor independently from state rules.",
                                "2. Track post-tax premium outflows and reserve-reimbursed claims separately to avoid double counting.",
                            ),
                        },
                    }),
                ),
            )

            # --- Tab 5: Risk & Cashflow Stress ---
            risk_tbl = self._comp("table").render(ctx, {
                "id": "tbl-risk",
                "headers": ("Risk Vector", "Affected Tiers", "Severity", "Structural Mitigation"),
                "rows": [
                    ("Q1 Front-Loading Cash Shock", "Pure HDHP Tiers", "High", "Maintain 4-month liquid reserve buffer + 0% provider installments"),
                    ("Mid-Year Coverage Transition Reset", "All Direct Tiers", "High", "Prefer low-sunk-deductible copay tier if transition < Month 9"),
                    ("Reserve Over-Contribution Penalty", "Non-HDHP Target", "Medium", "Cap monthly contributions at prorated K/12 window shown in gauge"),
                    ("Out-of-Network Travel Gap", "Regional Exclusive", "Medium", "Confirm national emergency vs elective network boundary before travel"),
                ],
            })
            panel_risk = Node(
                "section",
                {"id": "panel-risk", "class": "tab-panel", "role": "tabpanel", "data-panel-id": "risk"},
                (
                    self._comp("card").render(ctx, {
                        "id": "card-risk",
                        "eyebrow": "TAIL RISK & CASHFLOW STRESS",
                        "title": "Front-Loading, Reset Traps, and Reserve-Cap Boundaries",
                        "body": "Highlights non-linear failure modes that simple annual-average tables obscure.",
                        "hue": "ai",
                        "callout": "Key Insight: Pure HDHP structures exhibit a U-shaped advantage — strong at very low or very high utilization, vulnerable in mid-year reset transitions.",
                        "children_nodes": (risk_tbl,),
                    }),
                ),
            )

            # --- Tab 6: Synthetic Telemetry Ledger (Live Search + Category Dropdown) ---
            inp_search = self._comp("form_field").render(ctx, {
                "id": "ctrl-catalog-search",
                "field_type": "search",
                "label": "Filter Synthetic Provider / Service Ledger",
                "bind_key": "search",
                "placeholder": "Type e.g. Cascadia, Pharmacy, 18m...",
            })
            sel_cat = self._comp("form_field").render(ctx, {
                "id": "ctrl-catalog-cat",
                "field_type": "select",
                "label": "Service Category",
                "bind_key": "category",
                "value": "all",
                "options": [
                    {"value": "all", "label": "All Categories"},
                    {"value": "counseling", "label": "Counseling"},
                    {"value": "rehab", "label": "Rehabilitation"},
                    {"value": "primary", "label": "Primary Care"},
                    {"value": "specialty", "label": "Specialty"},
                    {"value": "diagnostics", "label": "Diagnostics"},
                    {"value": "pharmacy", "label": "Pharmacy"},
                    {"value": "hospital", "label": "Hospital"},
                ],
            })
            cat_tbl = self._comp("table").render(ctx, {
                "id": "tbl-catalog",
                "headers": ("ID", "Synthetic Provider", "Category", "Tier", "Visits/Yr", "Unit Rate", "Installment"),
                "empty_message": "No synthetic ledger entries match the current search filter.",
                "rows": [
                    {
                        "data-row-id": c["id"],
                        "data-category": c["category"],
                        "data-search-text": f"{c['id']} {c['provider']} {c['category']} {c['tier']} {c['installment']}",
                        "cells": (c["id"], c["provider"], c["category"], c["tier"], str(c["visits_yr"]), f"{c['unit_usd']:,} USD", c["installment"]),
                    }
                    for c in catalog
                ],
            })
            panel_measured = Node(
                "section",
                {"id": "panel-measured", "class": "tab-panel", "role": "tabpanel", "data-panel-id": "measured"},
                (
                    self._comp("card").render(ctx, {
                        "id": "card-catalog",
                        "eyebrow": "LIVE SUBSTRING SEARCH & CATEGORY FILTER",
                        "title": "Synthetic Service Utilization Ledger",
                        "body": "Uses XSS-safe pure substring matching (zero regex execution, zero raw-HTML injection) over synthetic provider records.",
                        "hue": "be",
                        "children_nodes": (
                            Node("div", {"class": "ctrl-grid"}, (inp_search, sel_cat)),
                            Node("div", {"id": "catalog-count-out", "class": "guard-toast"}, (f"{len(catalog)} / {len(catalog)} rows matching",)),
                            cat_tbl,
                        ),
                    }),
                ),
            )

            # --- Tab 7: Provenance & Schema ---
            prov_tbl = self._comp("table").render(ctx, {
                "id": "tbl-provenance",
                "headers": ("Governance Dimension", "Enforced Contract", "Status"),
                "rows": [
                    ("Base Class Engine", "patchwork_os.class_flow.FlowComponentBase (LoggableBase)", "Active"),
                    ("Registered Components", ", ".join(self.component_registry.list_component_ids()), "Sealed"),
                    ("Config Precedence", "config.json < input.json < --set (max 2 overrides)", "Locked"),
                    ("External Network Policy", "allow_external_network = false (zero CDN)", "Enforced"),
                    ("HTML/SVG Sanitizer", "Per-tag allowlist + sRGB stroke >= #4A4A4A + alpha=1.0", "Enforced"),
                    ("Clean-Room Leak Gate", "Canary-blind NFKC + percent + base64 scan", "Enforced"),
                    ("Synthetic Generator Seed", str(studio_input.get("seed", 202701)), "Deterministic"),
                ],
            })
            panel_sources = Node(
                "section",
                {"id": "panel-sources", "class": "tab-panel", "role": "tabpanel", "data-panel-id": "sources"},
                (
                    self._comp("card").render(ctx, {
                        "id": "card-provenance",
                        "eyebrow": "ENGINE PROVENANCE & LOCKED SCHEMA",
                        "title": "Patchwork-OS LoggableBase Artifact Engine Contract",
                        "body": "Every component inherits LoggableBase telemetry, frozen SHA-256 config digests, and ExitStack resource unwinding.",
                        "hue": "fe",
                        "children_nodes": (prov_tbl,),
                    }),
                ),
            )

            # --- Tab 8: Benchmarks ---
            rep_svg = self._comp("svg_chart").render(ctx, {
                "id": "svg-reputation",
                "chart_kind": "ranked_bar",
                "diagram_id": "diag-benchmarks",
                "aria_label": "Synthetic peer benchmark composite score horizontal bars",
                "caption": "Static high-contrast SVG bar chart rendered directly from synthetic benchmark inputs.",
                "view_box": "0 0 760 250",
                "initial_svg_nodes": _build_initial_reputation_svg(rep),
            })
            rep_tbl = self._comp("table").render(ctx, {
                "id": "tbl-reputation",
                "headers": ("Synthetic Tier", "Composite Score", "Median Claim Turnaround", "Portal UX", "Dispute Rate"),
                "rows": [(r["tier"], f"{r['score']} / 100", r["claims_speed"], r["digital_ux"], r["dispute_rate"]) for r in rep],
            })
            panel_rep = Node(
                "section",
                {"id": "panel-reputation", "class": "tab-panel", "role": "tabpanel", "data-panel-id": "reputation"},
                (
                    self._comp("card").render(ctx, {
                        "id": "card-benchmarks",
                        "eyebrow": "SYNTHETIC PEER BENCHMARKS",
                        "title": "Operational Service & Claim Turnaround Scorecard",
                        "body": "Synthetic comparative indicators illustrating multi-criteria scoring alongside net cost.",
                        "hue": "me",
                        "children_nodes": (rep_svg, rep_tbl),
                    }),
                ),
            )

            footer = Node(
                "footer",
                {"class": "footer-bar"},
                (
                    Node("span", {}, ("Patchwork-OS Artifact Studio · LoggableBase Class-Flow Engine · Zero-CDN Clean-Room Synthetic Edition",)),
                    Node("span", {}, (f"Config Digest: {self._config_digest[:23]}",)),
                ),
            )

            data_island = Node(
                "script",
                {"id": "studio-data", "type": "application/json"},
                (HtmlSerializer.escape_json_island(studio_input),),
                raw_content=True,
            )
            runtime_js = Node("script", {}, (_studio_js(),), raw_content=True)

            doc = Node(
                "html",
                {"lang": str(self.config.get("page", {}).get("lang") or "en")},
                (
                    Node(
                        "head",
                        {},
                        (
                            Node("meta", {"charset": "utf-8"}),
                            Node("meta", {"name": "viewport", "content": "width=device-width, initial-scale=1"}),
                            Node("title", {}, (str(meta["title"]),)),
                            Node("style", {}, (_studio_css(self.config.get("tokens") or {}),), raw_content=True),
                        ),
                    ),
                    Node(
                        "body",
                        {},
                        (
                            Node(
                                "main",
                                {"class": "shell"},
                                (
                                    hero,
                                    tab_nav,
                                    panel_summary,
                                    panel_plans,
                                    panel_sim,
                                    panel_roi,
                                    panel_risk,
                                    panel_measured,
                                    panel_sources,
                                    panel_rep,
                                    footer,
                                ),
                            ),
                            Node("noscript", {}, ("Enable JavaScript for interactive sliders, filters, and live SVG recomputation.",)),
                            data_island,
                            runtime_js,
                        ),
                    ),
                ),
            )

            # Audit AST before serialization, serialize, then audit HTML & Clean-Room leak gate.
            self.sanitizer.audit_node(doc)
            html_out = "<!DOCTYPE html>\n" + HtmlSerializer.render(doc) + "\n"
            san_report = self.sanitizer.audit_html(html_out)
            leak_report = self.scanner.scan_text(html_out, pointer="rendered_html")
            md_out = self._render_markdown_companion(studio_input, san_report)
            self.scanner.scan_text(md_out, pointer="rendered_markdown")

            html_sha = "sha256:" + hashlib.sha256(html_out.encode("utf-8")).hexdigest()
            md_sha = "sha256:" + hashlib.sha256(md_out.encode("utf-8")).hexdigest()
            receipt = {
                "ok": True,
                "schema_version": 1,
                "kind": "pwos-artifact-studio-receipt",
                "config_digest": self._config_digest,
                "components": list(self.component_registry.list_component_ids()),
                "tabs_count": len(tabs_spec),
                "html_bytes": len(html_out.encode("utf-8")),
                "html_sha256": html_sha,
                "markdown_bytes": len(md_out.encode("utf-8")),
                "markdown_sha256": md_sha,
                "sanitizer": san_report,
                "cleanroom": leak_report,
            }
            self.log_event("artifact.output.sealed", html_bytes=receipt["html_bytes"], exact_diagrams=san_report["exact_diagrams"])
            return html_out, md_out, receipt

    @staticmethod
    def _render_markdown_companion(studio_input: Mapping[str, Any], san_report: Mapping[str, Any]) -> str:
        meta = studio_input["meta"]
        plans = studio_input["plans"]
        mc = studio_input["monte_carlo"]
        wf = studio_input["waterfall"]
        catalog = studio_input["catalog"]
        rep = studio_input["reputation"]
        lines = [
            f"# {meta['h1']}",
            "",
            f"> {meta['capsule']}",
            "",
            str(meta["lead"]),
            "",
            "## 1. Six Synthetic Coverage Tiers",
            "",
            "| Option | Group | Monthly Premium | Deductible (Ind/Fam) | OOPM (Ind/Fam) | Coinsurance | Visit Copay | Reserve Eligible |",
            "|---|---|---:|---|---|---:|---:|---|",
        ]
        for p in plans:
            lines.append(
                f"| {p['name']} | {p['group']} | {p['monthly_premium']:,} USD | "
                f"{p['deductible_ind']:,} / {p['deductible_fam']:,} | {p['oopm_ind']:,} / {p['oopm_fam']:,} | "
                f"{p['coinsurance_pct']}% | {p['copay_visit']} USD | {'Yes' if p['reserve_eligible'] else 'No'} |"
            )
        lines.extend([
            "",
            "## 2. Synthetic Monte Carlo Distribution (Seeded)",
            "",
            "| Option | P10 | Mean | P95 |",
            "|---|---:|---:|---:|",
        ])
        for m in mc:
            lines.append(f"| {m['name']} | {m['p10']:,} USD | {m['mean']:,} USD | {m['p95']:,} USD |")
        lines.extend([
            "",
            "## 3. Exact Additive Waterfall Breakdown",
            "",
            f"- Base Premium: {wf['base']:,} USD",
        ])
        for d in wf["deltas"]:
            lines.append(f"- {d['label']}: {int(d['delta']):+,} USD")
        lines.append(f"- **Net Total**: {wf['total']:,} USD")
        lines.extend([
            "",
            "## 4. Synthetic Service Utilization Ledger",
            "",
            "| ID | Synthetic Provider | Category | Tier | Visits/Yr | Unit Rate | Installment |",
            "|---|---|---|---|---:|---:|---|",
        ])
        for c in catalog:
            lines.append(f"| {c['id']} | {c['provider']} | {c['category']} | {c['tier']} | {c['visits_yr']} | {c['unit_usd']:,} USD | {c['installment']} |")
        lines.extend([
            "",
            "## 5. Peer Benchmark Scorecard",
            "",
            "| Synthetic Tier | Score | Turnaround | Portal UX | Dispute Rate |",
            "|---|---:|---|---|---|",
        ])
        for r in rep:
            lines.append(f"| {r['tier']} | {r['score']} / 100 | {r['claims_speed']} | {r['digital_ux']} | {r['dispute_rate']} |")
        lines.extend([
            "",
            "## 6. Verification Summary",
            "",
            f"- Unique DOM IDs verified: `{san_report['unique_ids']}`",
            f"- Native zero-CDN exact SVG diagrams verified: `{san_report['exact_diagrams']}`",
            "- Clean-room zero-leak gate: `PASS`",
            "",
        ])
        return "\n".join(lines)

    def write_atomic(self, html_text: str, out_html: Path, md_text: str | None = None, out_md: Path | None = None) -> None:
        """Write output files atomically via temp file + os.replace so failures leave 0 partial bytes."""
        out_html.parent.mkdir(parents=True, exist_ok=True)
        tmp_html = None
        tmp_md = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=out_html.parent, delete=False, suffix=".tmp") as fh:
                tmp_html = Path(fh.name)
                fh.write(html_text)
            os.replace(tmp_html, out_html)
            tmp_html = None
            if md_text is not None and out_md is not None:
                out_md.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=out_md.parent, delete=False, suffix=".tmp") as fm:
                    tmp_md = Path(fm.name)
                    fm.write(md_text)
                os.replace(tmp_md, out_md)
                tmp_md = None
        finally:
            if tmp_html is not None and tmp_html.exists():
                tmp_html.unlink(missing_ok=True)
            if tmp_md is not None and tmp_md.exists():
                tmp_md.unlink(missing_ok=True)
