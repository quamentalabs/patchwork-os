# SPDX-License-Identifier: Apache-2.0
"""Offline, unprivileged UI checks. The HTTP contract is exercised separately."""

from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ASSETS = Path(__file__).resolve().parents[1] / "src" / "patchwork_os" / "assets"
SCRIPT = ASSETS / "pwos_cmd.js"


class AssetParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.scripts = []
        self.styles = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        assert all(not key.startswith("on") and key != "style" for key in attrs)
        assert tag not in {"style", "base", "iframe", "object", "embed"}
        if "id" in attrs:
            assert attrs["id"] not in self.ids
            self.ids.add(attrs["id"])
        if tag == "script":
            assert "defer" in attrs
            self.scripts.append(attrs["src"])
        if tag == "link":
            self.styles.append(attrs["href"])


def test_cmd_offline_markup():
    parser = AssetParser()
    parser.feed((ASSETS / "pwos_cmd.html").read_text(encoding="ascii"))
    assert parser.scripts == ["/assets/pwos_cmd.js"]
    assert parser.styles == ["/assets/pwos_cmd.css"]
    assert {"knowledge-map", "node-inspector", "token", "launch", "control",
            "line", "send", "close", "version", "flow"} <= parser.ids
    script = SCRIPT.read_text(encoding="ascii")
    assert set(re.findall(r'\$\("([\w-]+)"\)', script)) <= parser.ids
    assert "ResizeObserver" in script
    assert "/api/stream/terminal" in script
    assert "/assets/xterm.js" in script


@pytest.mark.parametrize("suffix", ["html", "css", "js"])
def test_cmd_no_remote_assets_or_active_sinks(suffix):
    content = (ASSETS / f"pwos_cmd.{suffix}").read_text(encoding="ascii")
    assert not re.search(
        r"""https?:|['"(]\s*//|@import|innerHTML|outerHTML|insertAdjacentHTML|document\.write"""
        r"""|\beval\s*\(|new\s+Function|javascript:|localStorage|sessionStorage|\.onData\(""",
        content, re.I,
    )


@pytest.mark.skipif(not shutil.which("node"), reason="optional JavaScript test runtime")
def test_cmd_untrusted_chunks_and_stale_cursor():
    subprocess.run(["node", "--check", str(SCRIPT)], check=True, timeout=10)
    harness = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const document = {
    addEventListener() {},
    createDocumentFragment() {
        return {items: [], append(item) { this.items.push(item); }};
    },
    createElement(tag) {
        assert.equal(tag, "span");
        return {set innerHTML(value) { throw Error("active markup"); }};
    },
};
const context = vm.createContext({document});
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
const {safe, screen, feed} = vm.runInContext(`({
    safe: new TerminalFilter(), screen: new TextGrid(),
    feed: applyEvent
})`, context);
const title = '<img src=x onerror="foo()">';
const sample = '\x1b[31mred\x1b[0m\r\n' + title +
    '\x1b]52;c;payload\x07\x1b]0;other\x1b\\\x1b]8;;url\x1b\\' +
    '\x1bP$qx\x1b\\\x1b[c\x1b[6n\x9b6n';
const clean = [...sample].map(chunk => safe.push(chunk)).join("");
assert.equal(clean, '\x1b[31mred\x1b[0m\r\n' + title);
const host = {replaceChildren(fragment) { this.items = fragment.items; }};
screen.write(clean);
screen.render(host);
assert.equal(host.items[0].className, "ansi-31");
assert.equal(host.items.map(x => x.textContent).join(""), "red\n" + title);
screen.write("\rY\bZ");
screen.render(host);
assert.equal(host.items.map(x => x.textContent).join(""), "red\nZ" + title.slice(1));
const pane = {id:"pane", birth:"now", after:2};
const event = {id:"pane", birth:"now", seq:2, kind:"output", text:"private"};
assert.equal(feed(pane, event), false);
assert.equal(feed(pane, {...event, seq:3, birth:"old"}), false);
assert.throws(() => feed(pane, {...event, seq:4}), /gap/);
"""
    subprocess.run(["node", "-e", harness, str(SCRIPT)], check=True, timeout=10)


@pytest.mark.skipif(not shutil.which("node"), reason="optional JavaScript test runtime")
def test_cmd_fit_and_keys_require_matching_grant():
    """Delayed fits and old callbacks must never target a replacement pane."""
    harness = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const effects = [];
let pending;
const element = {
    getBoundingClientRect: () => ({width: 10, height: 20}),
    clientWidth: 818, clientHeight: 480,
    children: [], classList: {toggle() {}}
};
const context = vm.createContext({
    document: {addEventListener() {}, getElementById() { return element; }},
    setTimeout(f) { pending = f; }, clearTimeout() {},
    async fetch(url, options) {
        const body = JSON.parse(options.body);
        effects.push([url, body]);
        return {ok: true, json: () => ({next_seq: body.seq + 1})};
    }
});
const run = script => vm.runInContext(script, context);
run(fs.readFileSync(process.argv[1], "utf8"));
(async () => {
    run('csrf = "session"; active = {id:"a", birth:"one"};');
    run('health = {cols:[10, 300], rows:[2, 120], fit_ms:50}; fit()');
    pending();
    assert.equal(effects.length, 0);
    run('const old = credit = {pane:active, lease:"first", next_seq:1}; fit()');
    run('active = {id:"a", birth:"two"}; credit = {pane:active, lease:"second", next_seq:1}');
    pending();
    await run('command(old, "keys", {text:"late"})');
    assert.equal(effects.length, 0);
    run('fit()');
    pending();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(effects.shift(), ["/api/panes/a/resize",
        {birth:"two", lease:"second", seq:1, cols:80, rows:24}]);
    await run('command(credit, "keys", {text:"live"})');
    assert.deepEqual(effects.shift(), ["/api/panes/a/keys",
        {birth:"two", lease:"second", seq:2, text:"live"}]);
    run('const last = credit; dropControl()');
    await run('command(last, "keys", {text:"stale"})');
    assert.equal(effects.length, 0);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(["node", "-e", harness, str(SCRIPT)], check=True, timeout=10)


@pytest.mark.skipif(not shutil.which("node"), reason="optional JavaScript test runtime")
def test_vendor_uses_public_buffer_without_injecting_styles():
    harness = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const host = {replaceChildren(fragment) { this.items = fragment.items; }};
let ready;
class Terminal {
    open() { throw Error("inline style insertion"); }
    write(text, callback) {
        this.buffer = {active:{length:1, getLine:() => ({translateToString:() => text})}};
        ready = callback;
    }
    resize() {}
    dispose() { this.disposed = true; }
}
const context = vm.createContext({
    window: {Terminal}, document: {addEventListener() {}, getElementById() { return host; }}
});
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
const {XTermView} = vm.runInContext("({XTermView})", context);
const view = new XTermView(host);
view.write("previous");
const stale = ready;
view.reset();
view.write("<local>");
ready();
stale();
assert.equal(host.textContent, "<local>");
"""
    subprocess.run(["node", "-e", harness, str(SCRIPT)], check=True, timeout=10)
