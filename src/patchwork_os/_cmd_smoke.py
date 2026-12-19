# SPDX-License-Identifier: Apache-2.0
"""A real disposable loopback client. No environment proxies or production state."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from ._cmd_files import STAMP, initialize_state
from .pwos_cmd import PwosCmdServer


def smoke(cfg):
    checks = {}
    app = None

    def check(name, passed):
        checks[name] = bool(passed)
        if not passed:
            raise RuntimeError(name)

    try:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            wiki = root / cfg["roots"]["wiki"]
            code = root / cfg["roots"]["code"]
            wiki.mkdir(parents=True)
            code.mkdir(parents=True)
            (wiki / "index.md").write_text("# Home\n[Guide](guide.md)\n", encoding="utf-8")
            (wiki / "guide.md").write_text("# Guide\n", encoding="utf-8")
            (code / "example.py").write_text("class Source: pass\n", encoding="utf-8")
            # The disposable probe always exercises the built-in offline renderer.
            settings = {**cfg, "port": 0, "vendor": {}}
            initialize_state(settings, root)
            start = monotonic()
            with PwosCmdServer(settings, root=root) as app:
                check("listener", app.port and monotonic() - start < 6)
                headers = {}
                state = app.state_dir
                token = app.auth.token
                file = state / "api.token"
                private = (file.read_text().strip() == token and file.stat().st_mode & 0o077 == 0
                           if os.name == "posix" else not file.exists())
                check("private_access", len(token) >= 32 and private)

                def get(path, body=None, *, status=200, extra=None):
                    with closing(HTTPConnection(app.host, app.port, timeout=5)) as conn:
                        raw = None if body is None else json.dumps(body).encode()
                        conn.request("GET" if raw is None else "POST", path, raw, {**headers, **(extra or {})})
                        r = conn.getresponse()
                        data = r.read()
                        if r.status != status or token.encode() in data:
                            raise RuntimeError("unexpected HTTP response")
                        if path == "/api/session":
                            cookie = r.getheader("Set-Cookie")
                            if "HttpOnly" not in cookie or "SameSite=Strict" not in cookie:
                                raise RuntimeError("missing cookie protection")
                            headers["Cookie"] = cookie.split(";")[0]
                        return json.loads(data) if "application/json" in r.getheader("Content-Type") else data

                health = get("/api/health")
                check("health", health["ready"] and health["components"] == 4)
                check("shell", get("/") and get("/assets/pwos_cmd.js"))
                get("/api/health", status=403, extra={"Host": "invalid"})
                headers.update({"Content-Type": "application/json", "Origin": app.url})
                get("/api/launch", {}, status=403, extra={"Origin": "null"})
                check("host_origin_drain", get("/api/health")["ready"])
                for path in ("/api/graph", "/api/panes"):
                    get(path, status=401)
                get("/api/launch", {}, status=401)
                check("unauthenticated_denied", app.terminals.launched_count == 0)
                auth = get("/api/session", {}, extra={"Authorization": "Bearer " + token})
                get("/api/launch", {}, status=403)
                headers["X-PWOS-CSRF"] = auth["csrf"]
                check("session_csrf", get("/api/panes")["panes"] == [])
                v = get("/api/version")
                check("version", v["deploy_stamp_ok"] and not v["restart_required"])
                flow = get("/api/flow/status")
                check("components", len(flow["components"]) == 4 and flow["lineage"])
                graph = get("/api/graph")
                check("map", {n["kind"] for n in graph["nodes"]} ==
                      {"markdown", "code", "component", "lineage"})
                node = graph["nodes"][0]
                check("inspect", get("/api/graph/node?id=" + node["id"])["node"] == node)
                get("/api/graph/node?id=../outside", status=400)
                get("/api/launch", {"cmd": "other"}, status=403)
                get("/api/launch", {"profile": "unknown"}, status=403)
                check("allowlist", app.terminals.launched_count == 0)
                pane = get("/api/launch", {"profile": "echo-worker"}, status=201)
                check("launched", pane["read_only"] and pane["owned"] and app.terminals.launched_count == 1)
                route = "/api/panes/" + pane["id"] + "/"
                birth = {"birth": pane["birth"]}
                denied = get(route + "keys", {**birth, "text": "refuse"}, status=423)
                check("read_only", denied["code"] == "READ_ONLY")
                grant = get(route + "control", {**birth, "action": "grant"})
                check("grant", len(grant["receipt_sha256"]) == 64 and not grant["read_only"])
                permit = dict(birth, lease=grant["lease"], seq=grant["next_seq"])
                marker = "sample-\u03bb"
                for text in (marker, "\r"):
                    reply = get(route + "keys", dict(permit, text=text))
                    permit["seq"] = reply["next_seq"]
                query = "?birth=" + pane["birth"]
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    polled = get(route + "output" + query)
                    if "".join(e["text"] for e in polled["events"]) == marker + "\r":
                        break
                    sleep(0.02)
                else:
                    raise RuntimeError("echo timeout")
                check("echo", polled["next"] > 0)
                with closing(HTTPConnection(app.host, app.port, timeout=5)) as conn:
                    conn.request("GET", "/api/stream/terminal" + query + "&id=" + pane["id"], headers=headers)
                    with conn.getresponse() as stream:
                        check("sse", stream.status == 200 and "text/event-stream" in stream.getheader("Content-Type"))
                        streamed = []
                        while len(streamed) < len(polled["events"]) and monotonic() < deadline:
                            line = stream.readline()
                            if line.startswith(b"data: "):
                                streamed.append(json.loads(line[6:]))
                        check("cursor_parity", streamed == polled["events"])
                size = {k: cfg["limits"][k][0] for k in ("cols", "rows")}
                get(route + "resize", {**permit, **size, "rows": False}, status=400)
                resize = get(route + "resize", {**permit, **size})
                check("resize", all(resize[k] == v for k, v in size.items()))
                revoked = get(route + "control", dict(birth, action="revoke", lease=grant["lease"]))
                get(route + "keys", dict(permit, seq=resize["next_seq"], text="no"), status=423)
                check("revoke", revoked["read_only"])
                new = get(route + "control", {**birth, "action": "grant"})
                check("closed", get(route + "close", dict(birth, seq=new["next_seq"], lease=new["lease"]))["closed"])
                check("launch_lineage", get("/api/flow/status")["state_version"] > flow["state_version"])
                (state / STAMP).write_text("{}", encoding="utf-8")
                check("stamp_drift", get("/api/version")["restart_required"] and not get("/api/health", status=503)["ready"])
            check("reaped", app.terminals.orphan_count == 0 and not file.exists())
            raw = (state / "class_flow.jsonl").read_bytes()
            lines = [json.loads(line) for line in raw.splitlines()]
            check("telemetry", token.encode() not in raw and b"sample-" not in raw
                  and [r["seq"] for r in lines] == list(range(1, len(lines) + 1))
                  and any(r.get("key") == "opened" and r.get("consumer") == "PwosCmdServer" for r in lines))
        check("removed", not root.exists())
    except Exception:
        return {"ok": False, "checks": checks, "code": "SMOKE_FAILED",
                "orphan_count": app.terminals.orphan_count if app else None}
    return {"ok": True, "checks": checks, "orphan_count": app.terminals.orphan_count}
