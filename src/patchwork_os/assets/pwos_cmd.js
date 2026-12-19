// SPDX-License-Identifier: Apache-2.0
"use strict";

const $ = id => document.getElementById(id);
function element(tag, text, className = "") {
    const item = document.createElement(tag);
    item.textContent = text;
    item.className = className;
    return item;
}

let csrf, health, active, credit, graph, selected;
const nodes = new Map();
const positions = new Map();
const query = fields => new URLSearchParams(fields).toString();

async function request(path, body, {token, signal, stream} = {}) {
    const headers = {};
    if (token) headers.Authorization = "Bearer " + token;
    else if (csrf) headers["X-PWOS-CSRF"] = csrf;
    if (body) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
        method: body ? "POST" : "GET", signal, headers, redirect: "error",
        mode: "same-origin", body: JSON.stringify(body),
    });
    if (!response.ok) {
        if (!token && [401, 403].includes(response.status)) {
            selectPane(null);
            $("telemetry").close();
            $("cockpit").hidden = true;
            $("gate").hidden = false;
            $("flow").disabled = true;
            $("notice").textContent = "Session expired. Reload to reconnect.";
            $("unlock").disabled = true;
            csrf = null;
        }
        throw new Error("Request refused (" + response.status + ")", {cause: response.status});
    }
    return stream ? response : response.json();
}

async function connect() {
    const token = $("token").value.trim();
    $("token").value = "";
    if (!token || $("unlock").disabled) return;
    $("unlock").disabled = true;
    try {
        health = await request("/api/health");
        csrf = (await request("/api/session", {}, {token})).csrf;
        $("gate").hidden = true;
        $("cockpit").hidden = false;
        $("flow").disabled = false;
        await startTerminal();
        refresh();
        updateStatus();
        setInterval(updateStatus, 5000);
    } catch {
        $("notice").textContent = "Check the server and access token, then try again.";
        $("unlock").disabled = false;
    }
}

async function updateStatus() {
    if (!csrf) return;
    try {
        const v = await request("/api/version");
        $("version").textContent = v.restart_required ? "RESTART REQUIRED" :
            (v.git_head || v.running_revision || "").slice(0, 8) + " " + v.stamp_status;
        $("version").classList.toggle("warn", v.restart_required);
        const status = await request("/api/flow/status");
        const entries = Object.entries(status.components);
        $("flow").textContent = status.flow_status + " / v" + status.state_version;
        $("report").replaceChildren(
            element("div", "Run " + status.run_id, "mono"),
            element("h3", "Components"),
            ...entries.map(([key, row]) => element("div", key + " / " + (row.phase || row.status))),
            element("h3", "Recent lineage"),
            ...status.lineage.slice(-25).map(edge => element("div",
                edge.producer + "  >  " + edge.key + "  >  " + (edge.consumers || edge.consumer), "mono"))
        );
    } catch {
        $("flow").textContent = "Unavailable";
    }
}

let refreshNumber = 0;
async function refresh(retry = true) {
    const number = ++refreshNumber;
    try {
        const [snapshot, list] = await Promise.all([request("/api/graph"), request("/api/panes")]);
        if (number !== refreshNumber) return;
        graph = snapshot;
        nodes.clear();
        graph.nodes.forEach(node => nodes.set(node.id, node));
        $("symbols-toggle").hidden = graph.nodes.filter(n => n.kind === "code").length <= 200;
        if (!nodes.has(selected)) selected = null;
        draw();
        inspect(selected || graph.nodes.find(node => node.kind === "component")?.id, retry);
        showTabs(list.panes);
    } catch {
        $("map-state").textContent = "Refresh failed. Check the service.";
    }
}

// Use one stable spiral per kind. Zoom reveals labels without changing positions.
const view = {x: 0, y: 0, zoom: 1};
const centers = new Map([
    ["code", [270, 270, 190]], ["component", [580, 245, 75]],
    ["markdown", [610, 88, 75]], ["lineage", [570, 405, 75]],
]);

function svg(tag, attrs) {
    const item = document.createElementNS($("map").namespaceURI, tag);
    for (const [name, value] of Object.entries(attrs)) item.setAttribute(name, value);
    return item;
}

function draw() {
    if (!graph) return;
    const scene = $("map");
    const enabled = new Set(Array.from(document.querySelectorAll('button[data-kind][aria-pressed="true"]'),
        button => button.dataset.kind));
    const term = $("search").value.toLowerCase();
    positions.clear();
    const matches = graph.nodes.filter(node => enabled.has(node.kind) &&
        node.label.toLowerCase().includes(term));
    // Search and linked selections can always reach individual symbols.
    const visible = term || $("symbols-toggle").hidden || $("symbols").checked ? matches :
        matches.filter(n => n.kind !== "code" || n.detail.symbol === "module" || n.id === selected);
    scene.classList.toggle("dense", visible.length > 200);
    for (const [kind, [cx, cy, radius]] of centers) {
        const group = visible.filter(node => node.kind === kind);
        group.forEach((node, i) => {
            const r = radius * Math.sqrt(i / group.length);
            positions.set(node.id, {
                x: cx + r * Math.cos(i * 2.4), y: cy + r * Math.sin(i * 2.4),
                r: Math.max(2.6, Math.min(9, radius / Math.sqrt(group.length) * .46)),
            });
        });
    }
    const edges = [], linked = [];
    const dots = [];
    const labels = [];
    const used = [];
    for (const edge of graph.edges) {
        const a = positions.get(edge.from), b = positions.get(edge.to);
        const highlighted = [edge.from, edge.to].includes(selected);
        if (a && b) (highlighted ? linked : edges).push(svg("line", {
            x1: a.x, y1: a.y, x2: b.x, y2: b.y,
            class: highlighted ? "linked" : "",
        }));
    }
    const scale = Math.sqrt(view.zoom) * (scene.clientWidth < 500 ? .65 : 1);
    const sorted = visible.sort((a, b) => Number(b.id === selected) - Number(a.id === selected));
    for (const node of sorted) {
        const {x, y, r} = positions.get(node.id);
        const dot = svg("circle", {"data-node-id": node.id, "data-kind": node.kind,
            cx: x, cy: y, r: r / scale, class: selected === node.id ? "hot" : ""});
        const title = svg("title", {});
        title.textContent = node.label;
        dot.append(title);
        dots.push(dot);
        if (used.length > 200 || used.some(p =>
            Math.abs(x - p.x) < 182 / scale && Math.abs(y - p.y) < 42 / scale)) continue;
        const label = svg("text", {
            transform: "translate(" + x + " " + (y - (r + 6) / scale) + ") scale(" + 1 / scale + ")",
            "text-anchor": "middle",
        });
        label.textContent = node.label.length > 22 ? node.label.slice(0, 20) + ".." : node.label;
        labels.push(label);
        used.push({x, y});
    }
    scene.replaceChildren(...edges, ...linked, ...dots, ...labels);
    frame();
    $("counts").textContent = visible.length + " / " + nodes.size + " nodes";
    const warnings = Object.values(graph.warnings || {}).reduce((a, b) => a + Number(b), 0);
    $("map-state").textContent = !visible.length ? "No matching nodes" :
        (edges.length + linked.length) + " links" + (warnings ? " / " + warnings + " warnings" : "");
    $("map-state").title = describe(graph.warnings || {});
    if (!$("results").hidden) {
        $("results").replaceChildren(...matches.map(node => {
            const button = element("button", node.label);
            button.dataset.kind = node.kind;
            button.onclick = () => {
                $("results").hidden = true;
                inspect(node.id);
                zoom(view.zoom === 1 ? 1.6 : 1);
            };
            return button;
        }));
    }
}

function describe(fields) {
    return Object.entries(fields).map(([key, value]) => key.replaceAll("_", " ") + " " + value).join(" / ");
}

function frame() {
    $("map").setAttribute("viewBox", [view.x, view.y, 760 / view.zoom, 500 / view.zoom].join(" "));
}
function zoom(ratio) {
    const pivot = positions.get(selected) || {x: 380, y: 250};
    view.zoom = Math.min(12, Math.max(1, view.zoom * ratio));
    view.x = view.zoom === 1 ? 0 : pivot.x - 380 / view.zoom;
    view.y = view.zoom === 1 ? 0 : pivot.y - 250 / view.zoom;
    draw();
}

async function inspect(id, retry = true) {
    const panel = $("node-inspector");
    if (!id) {
        panel.textContent = "Select a node to inspect it.";
        return;
    }
    const snapshot = graph;
    selected = id;
    panel.textContent = "Loading details...";
    try {
        const result = await request("/api/graph/node?" + query({id, revision: snapshot.revision}));
        if (selected !== id || graph !== snapshot) return;
        const node = result.node;
        draw();
        panel.replaceChildren(element("h3", node.label + " / " + node.kind),
            element("div", "ID " + node.id, "mono"),
            element("div", describe(node.detail || {})));
        for (const edge of [...result.incoming, ...result.outgoing]) {
            const next = edge.from === id ? edge.to : edge.from;
            const button = element("button", (edge.from === id ? "To " : "From ") +
                nodes.get(next).label + " / " + edge.kind);
            button.onclick = () => {
                $("search").value = "";
                document.querySelectorAll(".filters button").forEach(b => b.ariaPressed = "true");
                inspect(next);
                draw();
                zoom(1);
            };
            panel.append(button);
            if (edge.read) panel.append(element("div", describe(edge.read), "mono"));
        }
        panel.scrollTop = 0;
    } catch (error) {
        if (selected !== id || graph !== snapshot) return;
        if (error.cause === 409 && retry) refresh(false);
        else panel.textContent = "Details unavailable. Refresh the map.";
    }
}

function setupMap() {
    const map = $("map");
    new ResizeObserver(draw).observe(map);
    let start;
    map.oncontextmenu = event => event.preventDefault();
    map.onpointerdown = e => {
        map.setPointerCapture(e.pointerId);
        start = {x: e.clientX, y: e.clientY, id: e.target.dataset.nodeId, view: {...view}};
    };
    map.onpointermove = e => {
        if (!start) return;
        const dx = e.clientX - start.x, dy = e.clientY - start.y;
        if (Math.hypot(dx, dy) < 4) return;
        start.id = null;
        const unit = map.getScreenCTM().a;
        view.x = start.view.x - dx / unit;
        view.y = start.view.y - dy / unit;
        frame();
    };
    map.onpointerup = () => {
        if (start?.id) inspect(start.id);
        start = null;
    };
    map.onpointercancel = () => { start = null; };
    map.onwheel = event => {
        event.preventDefault();
        zoom(event.deltaY < 0 ? 1.25 : .8);
    };
    $("in").onclick = () => zoom(1.5);
    $("out").onclick = () => zoom(1 / 1.5);
    const reset = () => {
        Object.assign(view, {x: 0, y: 0, zoom: 1});
        draw();
    };
    $("reset").onclick = $("symbols").onchange = reset;
    document.querySelectorAll(".filters button").forEach(button => button.onclick = () => {
        button.ariaPressed = String(button.ariaPressed !== "true");
        reset();
    });
    $("search").oninput = $("search").onfocus = () => {
        $("results").hidden = false;
        reset();
    };
    $("finder").addEventListener("focusout", e => {
        if (!$("finder").contains(e.relatedTarget)) $("results").hidden = true;
    });
    $("finder").onkeydown = e => {
        if (e.key === "Escape") {
            $("search").focus();
            $("results").hidden = true;
        }
    };
}

// Across arbitrary output chunks, admit only text, editing keys and simple SGR.
class TerminalFilter {
    state = "text";
    push(chunk) {
        let text = "";
        for (const char of chunk) {
            if (this.state === "string") {
                if (/[\x07\x9c]/.test(char) || this.escape && char === "\\") this.state = "text";
                this.escape = char === "\x1b";
            } else if (char === "\x1b") {
                this.state = "escape";
            } else if (char === "\x9b" || this.state === "escape" && char === "[") {
                this.state = "control";
                this.params = "";
            } else if (/[\x90\x98\x9d-\x9f]/.test(char) || this.state === "escape" && "]PX^_".includes(char)) {
                this.state = "string";
                this.escape = false;
            } else if (this.state === "control") {
                if (/[@-~]/.test(char)) {
                    if (char === "m" && /^(0|3[0-79])?$/.test(this.params)) {
                        text += "\x1b[" + this.params + "m";
                    }
                    this.state = "text";
                } else if (this.params.length < 4) this.params += char;
            } else if (this.state === "escape") {
                this.state = "text";
            } else if (!/[\x00-\x07\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/.test(char)) {
                text += char;
            }
        }
        return text;
    }
}

class TextGrid {
    lines = [ [] ];
    col = 0;
    color = "";
    write(text) {
        for (const [char] of text.matchAll(/\x1b\[\d*m|./gsu)) {
            const row = this.lines.at(-1);
            if (char.startsWith("\x1b")) {
                const code = Number(char.slice(2, -1));
                this.color = code >= 30 && code <= 37 ? "ansi-" + code : "";
            } else if (char === "\r") this.col = 0;
            else if (char === "\b") this.col = Math.max(0, this.col - 1);
            else if (char === "\n") {
                this.lines.push([]);
                this.col = 0;
            } else {
                row[this.col++] = {char, color: this.color};
                if (this.col >= 512) {
                    this.lines.push([]);
                    this.col = 0;
                }
            }
            if (this.lines.length > 256) this.lines.shift();
        }
    }
    render(host) {
        const runs = [];
        for (const [index, row] of this.lines.entries()) {
            if (index) runs.push({color: "", text: "\n"});
            for (const {char, color} of row) {
                if (runs.at(-1)?.color !== color) runs.push({color, text: ""});
                runs.at(-1).text += char;
            }
        }
        const fragment = document.createDocumentFragment();
        for (const {text, color} of runs) fragment.append(element("span", text, color));
        host.replaceChildren(fragment);
        host.scrollTop = host.scrollHeight;
    }
}

// The vendor DOM renderer inserts inline styles. Keep the strict CSP by
// rendering its public terminal buffer into a preformatted text surface.
class XTermView {
    constructor(host) {
        this.host = host;
        this.reset();
    }
    reset() {
        this.terminal?.dispose();
        this.terminal = new window.Terminal({disableStdin: true, convertEol: true,
            scrollback: 256, cols: this.cols || 80, rows: this.rows || 24});
        this.host.textContent = "";
    }
    resize(cols, rows) {
        this.cols = cols;
        this.rows = rows;
        this.terminal.resize(cols, rows);
        this.paint();
    }
    write(text) {
        const terminal = this.terminal;
        terminal.write(text, () => {
            if (this.terminal === terminal) this.paint();
        });
    }
    paint() {
        const buffer = this.terminal.buffer.active;
        const lines = [];
        for (let i = 0; i < buffer.length; i++) {
            lines.push(buffer.getLine(i).translateToString(true));
        }
        this.host.textContent = lines.join("\n").trimEnd();
        this.host.scrollTop = this.host.scrollHeight;
    }
}

let vendor, grid, filter, pendingFrame;
function resetOutput() {
    filter = new TerminalFilter();
    grid = new TextGrid();
    vendor?.reset();
    $("output").replaceChildren();
}
function applyEvent(pane, event) {
    if (pane.id !== event.id || pane.birth !== event.birth || event.seq <= pane.after) return false;
    if (event.kind === "reset") {
        resetOutput();
        $("term-message").textContent = "Earlier output expired.";
    } else {
        if (event.seq !== pane.after + 1) throw Error("Output gap");
        if (event.kind === "closed") {
            pane.closed = true;
            dropControl();
            $("term-message").textContent = "Pane closed.";
        } else {
            const safe = filter.push(event.text);
            if (vendor) vendor.write(safe);
            else {
                grid.write(safe);
                if (!pendingFrame) pendingFrame = requestAnimationFrame(() => {
                    pendingFrame = null;
                    grid.render($("output"));
                });
            }
        }
    }
    pane.after = event.seq;
    return true;
}

const panePath = pane => "/api/panes/" + encodeURIComponent(pane.id) + "/";
async function watchPane(pane) {
    const signal = pane.reader.signal;
    const cursor = () => ({birth: pane.birth, after: pane.after});
    try {
        const path = "/api/stream/terminal?" + query({id: pane.id, ...cursor()});
        const response = await request(path, undefined, {signal, stream: true});
        const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
        let buffer = "";
        try {
            while (!pane.closed) {
                const {done, value} = await reader.read();
                if (signal.aborted || done) break;
                const frames = (buffer + value).split(/\r?\n\r?\n/);
                buffer = frames.pop();
                for (const frame of frames) {
                    const data = frame.split("\n").find(row => row.startsWith("data:"));
                    if (data) applyEvent(pane, JSON.parse(data.slice(5)));
                }
            }
        } finally {
            await reader.cancel();
        }
    } catch {
        if (signal.aborted) return;
    }
    while (!signal.aborted && !pane.closed) {
        try {
            const path = panePath(pane) + "output?" + query(cursor());
            const result = await request(path, undefined, {signal});
            if (signal.aborted) return;
            for (const event of result.events) applyEvent(pane, event);
            if (result.closed) break;
            await new Promise(resolve => setTimeout(resolve, health.poll_ms));
        } catch {
            if (!signal.aborted) {
                dropControl();
                $("term-message").textContent = "Output interrupted. Select the pane to reconnect.";
            }
            break;
        }
    }
}

let busy = false;
function controls() {
    $("control").disabled = busy || !active || active.closed;
    $("control").ariaPressed = String(Boolean(credit));
    $("control").textContent = credit ? "Release control" : "Take control";
    $("mode").textContent = credit ? "Driving" : "Read-only";
    $("mode").classList.toggle("active", Boolean(credit));
    $("line").disabled = !credit;
    $("line").placeholder = credit ? "Type a line and press Enter" : "Take control to send a line";
    $("send").disabled = $("close").disabled = busy || !credit;
    $("launch").disabled = busy;
    for (const button of $("tabs").children) button.disabled = busy;
}
function dropControl() {
    clearTimeout(credit?.timer);
    credit = null;
    $("line").value = "";
    controls();
}

async function action(fn) {
    if (busy || !csrf) return;
    busy = true;
    controls();
    try {
        await fn();
    } catch (error) {
        dropControl();
        $("term-message").textContent = error.cause === 423 ? "Control unavailable." :
            "Action unconfirmed. Check the pane before retrying.";
        refresh();
    } finally {
        busy = false;
        controls();
        fit();
    }
}

async function release() {
    if (!credit) return;
    const {pane, lease} = credit;
    dropControl();
    await request(panePath(pane) + "control", {action: "revoke", birth: pane.birth, lease});
    $("term-message").textContent = "Control released.";
}
async function grant() {
    const pane = active;
    const lease = await request(panePath(pane) + "control", {action: "grant", birth: pane.birth});
    if (pane !== active || pane.closed || !csrf) return;
    credit = {...lease, pane};
    credit.timer = setTimeout(() => {
        dropControl();
        $("term-message").textContent = "Control expired.";
    }, lease.expires_in_ms);
    $("term-message").textContent = "Control granted.";
    controls();
    $("line").focus();
}
async function command(permit, kind, data) {
    if (!permit || permit !== credit || active !== permit.pane || active.closed) return;
    const reply = await request(panePath(active) + kind, {
        birth: active.birth, seq: permit.next_seq, lease: permit.lease, ...data,
    });
    if (permit !== credit) return;
    permit.next_seq = reply.next_seq;
    return reply;
}

function sendLine() {
    const permit = credit;
    const line = $("line");
    if (busy || !permit || document.activeElement !== line || document.hidden) return;
    if (new TextEncoder().encode(line.value).length > health.max_key_bytes) {
        $("term-message").textContent = "Line too long. Limit " + health.max_key_bytes + " bytes.";
        return;
    }
    const text = line.value;
    line.value = "";
    action(async () => {
        if (text) await command(permit, "keys", {text});
        await command(permit, "keys", {text: "\r"});
        // Both echo adapters are byte-literal. Advance the display explicitly.
        await command(permit, "keys", {text: "\n"});
    });
}

let fitTimer;
function fit() {
    clearTimeout(fitTimer);
    const permit = credit;
    fitTimer = setTimeout(() => {
        const cell = $("cell").getBoundingClientRect();
        const host = vendor ? $("vendor") : $("output");
        if (!cell.width || !cell.height || !host.clientWidth || !host.clientHeight) return;
        const clamp = (value, [min, max]) => Math.max(min, Math.min(max, Math.floor(value)));
        const cols = clamp((host.clientWidth - 18) / cell.width, health.cols);
        const rows = clamp(host.clientHeight / cell.height, health.rows);
        vendor?.resize(cols, rows);
        $("renderer").textContent = (vendor ? "XTerm" : "Text") + " / " + cols + "x" + rows;
        if (!permit || credit !== permit || busy || permit.cols === cols && permit.rows === rows) return;
        action(async () => {
            const result = await command(permit, "resize", {cols, rows});
            if (result) Object.assign(permit, {cols, rows});
        });
    }, health.fit_ms);
}

function selectPane(pane) {
    active?.reader.abort();
    active = pane && {...pane, reader: new AbortController(), after: 0};
    dropControl();
    resetOutput();
    $("empty").hidden = Boolean(active);
    $("output").hidden = !active || Boolean(vendor);
    $("vendor").hidden = !active || !vendor;
    $("term-message").textContent = "";
    if (active) watchPane(active);
    fit();
}

function showTabs(panes) {
    if (busy) return;
    if (!active && panes.length) selectPane(panes[0]);
    if (active && !panes.some(p => p.id === active.id && p.birth === active.birth)) selectPane(null);
    $("tabs").replaceChildren(...panes.map(pane => {
        const tab = element("button", pane.profile + " / " + pane.id.slice(0, 6));
        tab.ariaPressed = String(active?.id === pane.id && active.birth === pane.birth);
        tab.onclick = () => action(async () => {
            await release();
            selectPane(pane);
            for (const item of $("tabs").children) item.ariaPressed = String(item === tab);
        });
        return tab;
    }));
}

function loadAsset(tag, url) {
    const asset = document.createElement(tag);
    if (tag === "script") asset.src = url;
    else {
        asset.rel = "stylesheet";
        asset.href = url;
    }
    return new Promise((resolve, reject) => {
        asset.onload = resolve;
        asset.onerror = reject;
        document.head.append(asset);
    });
}
async function startTerminal() {
    const profiles = (health.profiles || ["echo-worker"]).filter(
        id => id === "echo-worker" || id === "pty-echo");
    $("profile").replaceChildren(...profiles.map(id => element("option", id)));
    if (profiles.length > 1) {
        $("profile").hidden = false;
        $("launch").textContent = "+ Launch";
    }
    new ResizeObserver(fit).observe($("display"));
    if (!health.vendor) return;
    try {
        await loadAsset("link", "/assets/xterm.css");
        await loadAsset("script", "/assets/xterm.js");
        if (active) return;
        const view = new XTermView($("vendor"));
        view.paint();
        vendor = view;
    } catch {
        $("vendor").replaceChildren();
        $("term-message").textContent = "Using the built-in renderer.";
    }
}

document.addEventListener("DOMContentLoaded", () => {
    setupMap();
    $("unlock").onclick = connect;
    $("token").onkeydown = e => { if (e.key === "Enter") connect(); };
    $("refresh").onclick = () => refresh();
    $("flow").onclick = () => $("telemetry").showModal();
    $("dismiss").onclick = () => $("telemetry").close();
    $("control").onclick = () => action(credit ? release : grant);
    $("launch").onclick = () => action(async () => {
        const profile = $("profile").value;
        await release();
        selectPane(await request("/api/launch", {profile}));
        refresh();
        updateStatus();
    });
    $("close").onclick = () => action(async () => {
        await command(credit, "close", {});
        selectPane(null);
        refresh();
    });
    $("send").onclick = () => {
        $("line").focus();
        sendLine();
    };
    $("line").onkeydown = e => { if (e.key === "Enter" && !e.isComposing && !e.repeat) sendLine(); };
});
