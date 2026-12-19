# SPDX-License-Identifier: Apache-2.0
"""Exercise the delegated CLI and its real listener, including refusal paths."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from patchwork_os import cli, web

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/pwos_cmd.example.json"


def test_delegated_cli():
    assert cli.DELEGATED_COMMANDS.get("cmd") == "pwos_cmd"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = json.loads(CONFIG.read_text())
    wiki = tmp_path / cfg["roots"]["wiki"]
    code = tmp_path / cfg["roots"]["code"]
    wiki.mkdir(parents=True)
    code.mkdir(parents=True)
    (wiki / "index.md").write_text("---\ntitle: hidden-canary\n---\n# Home\n[Next](page.md) [Bad](gone.md)")
    (wiki / "page.md").write_text("# End\n")
    (code / "one.py").write_text("from .two import Other\nclass Reader:\n    def read(self): pass\n")
    (code / "two.py").write_text("class Other: pass\n")
    (code / "broken.py").write_text("def bad(\n")
    return cfg


def test_doctor_init_and_drift(workspace, capsys):
    config = Path("base.json")
    config.write_text(json.dumps(workspace))
    Path("tasks.json").write_text('{"port": 1010}')
    base = ["cmd", "--config-json", str(config), "--input-json", "tasks.json", "--set", "port=0"]
    state = Path(workspace["state_dir"])
    stamp = state / ".deploy-version.json"
    assert cli.main([*base, "doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["port"] == 0
    assert cli.main([*base, "doctor", "--strict"]) == 1
    assert not state.exists()
    assert cli.main([*base, "init"]) == 0
    original = stamp.read_bytes()
    assert cli.main([*base, "init"]) == 0 and stamp.read_bytes() == original
    assert cli.main([*base, "doctor", "--strict"]) == 0
    stamp.write_bytes(b"{}")
    assert cli.main([*base, "init"]) == 1 and stamp.read_bytes() == b"{}"
    assert cli.main([*base, "init", "--restamp"]) == 0 and stamp.read_bytes() == original
    stamp.write_bytes(b" " * 5000 + original)
    assert cli.main([*base, "doctor", "--strict"]) == 1


@pytest.mark.parametrize("field,value", [
    ("host", "example.invalid"), ("read_only", False), ("profiles", ["custom"]),
    ("state_dir", "../outside"), ("security_locked_keys", []), ("port", True),
    ("roots", {"wiki": "src", "code": "src/pkg"}), ("unknown", 1),
])
def test_base_guard(workspace, field, value):
    workspace[field] = value
    Path("base.json").write_text(json.dumps(workspace))
    assert cli.main(["cmd", "init", "--config-json", "base.json"]) == 2
    assert not Path(".patchwork").exists()


@pytest.mark.parametrize("pair", ["host=localhost", "limits.max_scrollback_bytes=1000",
                                   "read_only=false", "profiles=[]", ".port=2", "port=0.0"])
def test_config_lock_and_closed_overlay(pair):
    base = ["cmd", "--config-json", str(CONFIG)]
    assert cli.main([*base, "--set", pair, "doctor"]) == 2


def test_guard_early_layers(workspace):
    for payload in ('{"port":true}', '{"port": 2, "port":3}', '{"typo":0}', '{"limits":{}}'):
        Path("input.json").write_text(payload)
        assert cli.main(["cmd", "--config-json", str(CONFIG), "--input-json", "input.json",
                         "--set", "port=0", "doctor"]) == 2


@pytest.fixture
def server(workspace):
    from patchwork_os import pwos_cmd as cmd
    cfg = cmd.load_config(workspace)
    cmd.initialize_state(cfg)
    with cmd.PwosCmdServer(cfg) as app:
        yield app
    assert app.terminals.orphan_count == 0
    assert not app.registry.status_all()
    assert not (Path(workspace["state_dir"]) / "api.token").exists()


def request(app, path, body=None, headers=None, *, method=None):
    with closing(HTTPConnection(app.host, app.port, timeout=5)) as conn:
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
        conn.request(method or ("GET" if body is None else "POST"), path, body, headers or {})
        response = conn.getresponse()
        data = response.read()
        if response.getheader("Content-Type", "").startswith("application/json"):
            data = json.loads(data)
        return response.status, data, response.headers


def login(app):
    headers = {"Origin": app.url, "Content-Type": "application/json",
               "Authorization": "Bearer " + app.auth.token}
    status, data, meta = request(app, "/api/session", {}, headers)
    assert status == 200
    cookie = meta["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    headers.pop("Authorization")
    return {**headers, "Cookie": cookie.split(";")[0], "X-PWOS-CSRF": data["csrf"]}


def test_headers_auth_and_drain(server, monkeypatch, capsys):
    calls = []
    original = web.drain_rejected_post

    def record(handler, limits):
        calls.append(limits)
        original(handler, limits)

    monkeypatch.setattr(web, "drain_rejected_post", record)
    headers = login(server)
    status, page, meta = request(server, "/")
    assert status == 200 and b"<script" in page
    assert server.auth.token.encode() not in page and headers["X-PWOS-CSRF"].encode() not in page
    assert "unsafe-inline" not in meta["Content-Security-Policy"]
    assert "script-src 'self'" in meta["Content-Security-Policy"]
    for path in ("/", "/api/version", "/assets/pwos_cmd.js", "/api/graph", "/api/stream/terminal"):
        for name, value in (("Host", "localhost"), ("Origin", "null"), ("Sec-Fetch-Site", "cross-site")):
            assert request(server, path, headers={**headers, name: value})[0] == 403
    for path in ("/api/graph", "/api/panes", "/api/flow/status"):
        assert request(server, path)[0] == 401
    for name, value, expected in [("Origin", "null", 403), ("Cookie", "", 401),
                                  ("X-PWOS-CSRF", "invalid", 403), ("Content-Type", "text/plain", 415)]:
        assert request(server, "/api/launch", {}, {**headers, name: value})[0] == expected
    assert request(server, "/api/launch", b"x" * 20000, headers)[0] == 413
    assert request(server, "/api/unknown", {}, headers)[0] == 404
    assert request(server, "/api/launch", b'{"profile":"a","profile":"b"}', headers)[0] == 400
    assert len(calls) == 6 and server.terminals.launched_count == 0
    assert server.auth.token not in str(capsys.readouterr())


def test_graph_lineage_and_inspector(server):
    headers = login(server)
    graph = request(server, "/api/graph", headers=headers)[1]
    assert "hidden-canary" not in str(graph)
    assert {n["kind"] for n in graph["nodes"]} == {"code", "markdown", "component", "lineage"}
    assert {"links_to", "defines", "imports", "consumed_by"} <= {e["kind"] for e in graph["edges"]}
    assert graph["warnings"]["broken_links"] == graph["warnings"]["syntax_errors"] == 1
    nodes = {n["id"]: n for n in graph["nodes"]}
    assert len(nodes) == len(graph["nodes"])
    assert all(e["from"] in nodes and e["to"] in nodes for e in graph["edges"])
    route = "/api/graph/node?id="
    node_id = next(iter(nodes))
    assert request(server, route + node_id, headers=headers)[1]["node"] == nodes[node_id]
    assert request(server, route + node_id + "&revision=old", headers=headers)[0] == 409
    assert request(server, route + "../../outside", headers=headers)[0] == 400
    assert request(server, route + node_id + "&id=a", headers=headers)[0] == 400
    assert request(server, "/api/graph", headers=headers)[1] == graph
    assert request(server, "/api/launch", {"profile": "echo-worker"}, headers)[0] == 201
    status = request(server, "/api/flow/status", headers=headers)[1]
    assert len(status["components"]) == 4 and status["state_version"] >= 2
    reads = request(server, "/api/graph", headers=headers)[1]["edges"]
    assert {e["read"]["consumer"] for e in reads if e.get("read", {}).get("key") == "opened"} == {
        "PwosCmdServer", "FlowStatusService"}


def test_two_pages_one_controller_and_stamp_gate(server):
    a, b = login(server), login(server)
    for body in ({"cmd": "echo"}, {"profile": "echo-worker", "argv": []}, {"profile": "missing"}):
        assert request(server, "/api/launch", body, a)[0] in (400, 403)
    assert server.terminals.launched_count == 0
    pane = request(server, "/api/launch", {"profile": "echo-worker"}, a)[1]
    route = "/api/panes/" + pane["id"]
    grant = {"action": "grant", "birth": pane["birth"]}
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda h: request(server, route + "/control", grant, h), (a, b)))
    assert sum(r[0] == 200 for r in replies) == 1
    if replies[0][0] != 200:
        a, b = b, a
    lease = next(r[1] for r in replies if r[0] == 200)
    args = {"birth": pane["birth"], "lease": lease["lease"], "seq": lease["next_seq"], "text": "hello"}
    assert request(server, route + "/keys", args, b)[0] == 423
    assert request(server, route + "/keys", args, a)[0] == 200
    assert request(server, route + "/keys", args, a)[0] == 409
    (server.state_dir / ".deploy-version.json").write_text("{}")
    assert request(server, "/api/version")[1]["restart_required"]
    assert request(server, "/api/health")[0] == 503
    assert request(server, route + "/keys", {**args, "seq": 2}, a)[0] == 503
    assert request(server, route + "/control", {**grant, "action": "revoke", "lease": args["lease"]}, a)[0] == 200


def test_confined_reads_and_exclusive_state(workspace, tmp_path):
    from patchwork_os import pwos_cmd as cmd
    cfg = cmd.load_config(workspace)
    cmd.initialize_state(cfg)
    with cmd.PwosCmdServer(cfg):
        with pytest.raises(OSError):
            cmd.initialize_state(cfg, restamp=True)
    if os.name == "posix":
        (tmp_path / "elsewhere.md").write_text("private")
        (tmp_path / "knowledge/link.md").symlink_to(tmp_path / "elsewhere.md")
        with pytest.raises((ValueError, OSError, RuntimeError)):
            with cmd.PwosCmdServer(cfg):
                pytest.fail("followed link")


def test_disposable_smoke(tmp_path):
    result = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "patchwork_os.cli",
                             "cmd", "--config-json", str(CONFIG), "smoke"], cwd=tmp_path,
                            env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, timeout=30, capture_output=True)
    assert result.returncode == 0, (result.stderr, result.stdout)
    receipt = json.loads(result.stdout)
    assert receipt["ok"] and receipt["orphan_count"] == 0
    assert len(receipt["checks"]) >= 20 and all(receipt["checks"].values())
    assert not list(tmp_path.iterdir())


def test_installer_hardlinks_only_for_package(workspace, monkeypatch, tmp_path):
    from patchwork_os import _cmd_files as files

    package = tmp_path / "installed"
    (package / "assets").mkdir(parents=True)
    for name in files.ASSETS:
        cached = tmp_path / name
        cached.write_bytes((files.PACKAGE / "assets" / name).read_bytes())
        (package / "assets" / name).hardlink_to(cached)
    monkeypatch.setattr(files, "PACKAGE", package)
    assert files.read_assets(tmp_path, workspace)["pwos_cmd.html"].startswith(b"<!doctype html>")
    with pytest.raises(ValueError):
        files.bounded_read(tmp_path / "pwos_cmd.html", 65536)


def test_deployment_identity_uses_git_without_spawning(workspace, monkeypatch, tmp_path):
    from patchwork_os import _cmd_files as files
    from shutil import copytree

    package = tmp_path / "src" / "installed"
    copytree(files.PACKAGE, package)
    monkeypatch.setattr(files, "PACKAGE", package)
    git = tmp_path / ".git"
    git.mkdir()
    first, second = "a" * 40, "b" * 40
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "packed-refs").write_text(first + " refs/heads/main\n")
    files.initialize_state(workspace)
    state = tmp_path / workspace["state_dir"]
    loaded = files.measure(files.read_assets(tmp_path, workspace))
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_kw: pytest.fail("subprocess on version path"))
    assert files.version(state, loaded)["git_head"] == first
    (git / "HEAD").write_text(second)
    assert files.version(state, loaded)["stamp_status"] == "mismatch"
    (git / "HEAD").write_text("invalid")
    assert files.version(state, loaded)["stamp_status"] == "unverified"
    (git / "HEAD").write_text(first)
    (package / "pwos_cmd.py").write_text("# changed\n")
    assert files.version(state, loaded)["restart_required"]


def test_page_limits_and_expiry(workspace, monkeypatch):
    from patchwork_os import pwos_cmd as cmd, _cmd_http as http

    workspace["limits"]["max_pages"] = 1
    cmd.initialize_state(workspace)
    with cmd.PwosCmdServer(workspace) as app:
        headers = login(app)
        bootstrap = {"Authorization": "Bearer " + app.auth.token, "Origin": app.url,
                     "Content-Type": "application/json"}
        assert request(app, "/api/session", {}, bootstrap)[0] == 429
        pane = request(app, "/api/launch", {"profile": "echo-worker"}, headers)[1]
        path = "/api/panes/" + pane["id"] + "/control"
        grant = {"action": "grant", "birth": pane["birth"]}
        assert request(app, path, grant, headers)[0] == 200
        monkeypatch.setattr(http, "monotonic", lambda: time.monotonic() + 2000)
        assert request(app, "/api/graph", headers=headers)[0] == 403
        assert request(app, path, grant, login(app))[0] == 200


def test_stream_capacity_leaves_control_available(workspace):
    from patchwork_os import pwos_cmd as cmd

    workspace["limits"].update(max_streams=1, max_handlers=3)
    cmd.initialize_state(workspace)
    with cmd.PwosCmdServer(workspace) as app, closing(HTTPConnection(
            app.host, app.port, timeout=3)) as stream:
        headers = login(app)
        pane = request(app, "/api/launch", {"profile": "echo-worker"}, headers)[1]
        query = "/api/stream/terminal?id=" + pane["id"] + "&birth=" + pane["birth"]
        stream.request("GET", query, headers=headers)
        with stream.getresponse() as response:
            assert response.status == 200 and response.readline().startswith(b":")
            assert request(app, query, headers=headers)[0] == 429
            path = "/api/panes/" + pane["id"] + "/control"
            data = {"action": "grant", "birth": pane["birth"]}
            grant = request(app, path, data, headers)[1]
            revoke = {**data, "action": "revoke", "lease": grant["lease"]}
            assert request(app, path, revoke, headers)[1]["read_only"]


def test_trace_events_are_bounded_independently_of_launch_count(workspace):
    from patchwork_os import pwos_cmd as cmd

    workspace["limits"]["max_trace_events"] = 8
    cmd.initialize_state(workspace)
    with cmd.PwosCmdServer(workspace) as app:
        headers = login(app)
        pane = request(app, "/api/launch", {"profile": "echo-worker"}, headers)[1]
        path = "/api/panes/" + pane["id"] + "/control"
        data = {"action": "grant", "birth": pane["birth"]}
        for _ in range(5):
            grant = request(app, path, data, headers)[1]
            revoke = {**data, "action": "revoke", "lease": grant["lease"]}
            assert request(app, path, revoke, headers)[1]["read_only"]
        assert app.flow_status()["trace_dropped"] == 8
    rows = (app.state_dir / "class_flow.jsonl").read_text().splitlines()
    assert len([r for r in rows if not json.loads(r)["event_kind"].startswith("lifecycle.")]) == 8


@pytest.mark.skipif(os.name != "posix", reason="POSIX foreground signal and private file")
def test_foreground_stop_with_open_stream(workspace):
    from types import SimpleNamespace
    from patchwork_os import pwos_cmd as cmd
    from urllib.parse import urlsplit

    cmd.initialize_state(workspace)
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-B", "-m", "patchwork_os.cli", "cmd",
                             "serve", "--config-json", str(CONFIG)], env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        import select
        assert select.select([proc.stdout], [], [], 8)[0]
        url = proc.stdout.readline().strip()
        token = Path(workspace["state_dir"]) / "api.token"
        auth = SimpleNamespace(token=token.read_text().strip())
        app = SimpleNamespace(host=urlsplit(url).hostname, port=urlsplit(url).port, config=workspace, auth=auth, url=url)
        assert app.port and auth.token not in url and token.stat().st_mode & 0o077 == 0
        headers = login(app)
        pane = request(app, "/api/launch", {"profile": "echo-worker"}, headers)[1]
        with closing(HTTPConnection(app.host, app.port, timeout=5)) as stream:
            query = "/api/stream/terminal?id=" + pane["id"] + "&birth=" + pane["birth"]
            stream.request("GET", query, headers=headers)
            with stream.getresponse() as response:
                assert response.status == 200
                proc.send_signal(signal.SIGTERM)
                out, err = proc.communicate(timeout=8)
                assert proc.returncode == 0 and not token.exists()
                assert auth.token not in out + err and not err
                assert not response.read().strip(b": alive\n")
        with pytest.raises(OSError):
            request(app, "/api/health")
        cmd.initialize_state(workspace)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5)


def test_doctor_reserves_space_for_live_projection(workspace, tmp_path):
    from patchwork_os import pwos_cmd as cmd
    workspace["limits"]["max_nodes"] = 12
    assert not cmd.doctor(workspace, tmp_path)["checks"]["graph"]
    cmd.initialize_state(workspace)
    with pytest.raises(RuntimeError), cmd.PwosCmdServer(workspace):
        pytest.fail("cannot admit the configured retained run budget")


def test_relative_import_from_root_and_stdlib_diagnostics(workspace):
    from patchwork_os import pwos_cmd as cmd
    root = Path(workspace["roots"]["code"])
    (root / "__init__.py").write_text("import json\nfrom . import one\n")
    cmd.initialize_state(workspace)
    with cmd.PwosCmdServer(workspace) as app:
        graph = app.graph
        labels = {n["id"]: n["label"] for n in graph.nodes}
        edges = [(labels[e["from"]], labels[e["to"]]) for e in graph.edges if e["kind"] == "imports"]
        assert ("__init__", "one") in edges
        assert graph.warnings["unresolved_imports"] == 0


def test_optional_assets_are_digest_pinned(workspace, tmp_path):
    from hashlib import sha256
    from patchwork_os import pwos_cmd as cmd
    vendor = tmp_path / "web/vendor"
    vendor.mkdir(parents=True)
    for name, payload in (("xterm.js", b"/* local script */"), ("xterm.css", b"/* local style */")):
        (vendor / name).write_bytes(payload)
        workspace["vendor"][name] = sha256(payload).hexdigest()
    cmd.initialize_state(workspace)
    with cmd.PwosCmdServer(workspace) as app:
        assert request(app, "/api/health")[1]["vendor"]
        assert request(app, "/assets/xterm.js")[1] == b"/* local script */"
        assert request(app, "/assets/../pwos_cmd.py")[0] == 404
    (vendor / "xterm.js").write_bytes(b"changed")
    assert not cmd.doctor(workspace, tmp_path)["checks"]["assets"]
    assert not cmd.PwosCmdServer(workspace).safe_initialize()


def test_duplicate_headers_and_method_refusal(server):
    with closing(HTTPConnection(server.host, server.port, timeout=3)) as conn:
        conn.putrequest("POST", "/api/session")
        conn.putheader("Origin", server.url)
        conn.putheader("Origin", server.url)
        conn.putheader("Content-Length", "2")
        conn.endheaders(b"{}")
        with conn.getresponse() as response:
            assert response.status == 403 and json.load(response)["code"] == "DUPLICATE_HEADER"
    status, data, _ = request(server, "/api/panes", method="DELETE")
    assert status == 405 and data["code"] == "METHOD_REFUSED"


def test_literal_loopback_and_no_dns(workspace, monkeypatch, tmp_path):
    import socket
    from patchwork_os import pwos_cmd as cmd
    monkeypatch.setattr(socket, "getfqdn", lambda *args: pytest.fail("reverse lookup"))
    assert workspace["host"] == "localhost"
    cmd.initialize_state(workspace, root=tmp_path)
    with cmd.PwosCmdServer(workspace, root=tmp_path) as app:
        assert app.host == socket.inet_ntoa(socket.INADDR_LOOPBACK.to_bytes(4, "big"))
        assert app.listener.server_address == (app.host, app.port)


def test_doctor_runs_local_probes_without_socket_or_state(workspace, tmp_path, monkeypatch):
    import socket
    from patchwork_os import pwos_cmd as cmd

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: pytest.fail("network probe"))
    monkeypatch.setattr(socket, "socket", lambda *_a, **_kw: pytest.fail("socket creation"))
    report = cmd.doctor(cmd.load_config(workspace), tmp_path)
    checks = report["checks"]
    assert checks["telemetry_imports"] and checks["class_flow_sink"]
    assert checks["skill_budget"] and checks["http_bounds"]
    assert type(report["fts5_available"]) is bool
    assert not Path(workspace["state_dir"]).exists()


def test_server_does_not_disclose_credentials_or_argv(server):
    headers = login(server)
    token = server.auth.token
    origin = {"Content-Type": "application/json", "Origin": server.url}
    assert request(server, "/api/session", {}, {**origin, "Authorization": "Bearer wrong"})[0] == 401
    assert request(server, "/api/launch", {"profile": "echo-worker"},
                   {k: v for k, v in headers.items() if k != "Origin"})[0] == 403
    for path in ("/api/flow/status", "/api/graph", "/api/version", "/api/health",
                 "/api/panes", "/", "/assets/pwos_cmd.js", "/assets/pwos_cmd.css"):
        rc, body, _ = request(server, path, headers=headers)
        assert rc == 200
        for value in (token, headers["X-PWOS-CSRF"], headers["Cookie"], str(server.state_dir), sys.executable):
            assert value not in str(body)
    assert not server.terminals.launched_count
