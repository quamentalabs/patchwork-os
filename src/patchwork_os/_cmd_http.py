# SPDX-License-Identifier: Apache-2.0
"""Bounded loopback transport. Only authenticated page handles reach the services."""
from socketserver import TCPServer
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import secrets
import socket
from threading import BoundedSemaphore, Lock, Timer
from time import monotonic
from urllib.parse import parse_qsl, urlsplit

from . import cockpit_v2_runtime as protocol, web
from ._cmd_files import canonical, strict_object
from ._cmd_panes import CmdError

PANE = re.compile(r"/api/panes/([a-zA-Z0-9_-]+)/(output|control|keys|resize|close)")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'")


class AuthState:
    """Short-lived pages share a browser cookie but never a controller identity."""

    def __init__(self, limits, revoke):
        self.token = secrets.token_urlsafe(32)
        self.cookie_name = "pwos_" + secrets.token_hex(8)
        self.pages = {}
        self.limits = limits
        self.lock = Lock()
        self.revoke = revoke

    def _cookie(self, headers):
        parts = [p.strip().partition("=")[2] for p in headers.get("Cookie", "").split(";")
                 if p.strip().partition("=")[0] == self.cookie_name]
        if len(parts) == 1 and parts[0].isascii():
            return parts[0]
        return ""

    def _expire(self):
        now = monotonic()
        for csrf, (_, page, expiry) in list(self.pages.items()):
            if expiry <= now:
                del self.pages[csrf]
                self.revoke(page)

    def open(self, headers):
        value = headers.get("Authorization", "")
        if not value.isascii() or not secrets.compare_digest(value, "Bearer " + self.token):
            raise CmdError(401, "UNAUTHORIZED")
        with self.lock:
            self._expire()
            if len(self.pages) >= self.limits["max_pages"]:
                raise CmdError(429, "CAPACITY")
            sid = self._cookie(headers)
            if not any(secrets.compare_digest(sid, v[0]) for v in self.pages.values()):
                sid = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(32)
            self.pages[csrf] = (sid, secrets.token_hex(16), monotonic() + self.limits["page_seconds"])
            return {"csrf": csrf}, f"{self.cookie_name}={sid}; Path=/api/; HttpOnly; SameSite=Strict"

    def authenticate(self, headers):
        with self.lock:
            self._expire()
            sid = self._cookie(headers)
            if not sid:
                raise CmdError(401, "UNAUTHORIZED")
            if "Authorization" in headers:
                raise CmdError(403, "AMBIGUOUS_AUTH")
            record = self.pages.get(headers.get("X-PWOS-CSRF"))
            if record is None or not secrets.compare_digest(record[0], sid):
                raise CmdError(403, "FORBIDDEN")
            return record[1]

    def check(self, page):
        with self.lock:
            self._expire()
            if not any(v[1] == page for v in self.pages.values()):
                raise CmdError(403, "PAGE_EXPIRED")


class Listener(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = False

    def __init__(self, app):
        self.app = app
        self.slots = BoundedSemaphore(app.limits["max_handlers"])
        self.streams = BoundedSemaphore(app.limits["max_streams"])
        super().__init__((app.host, app.config["port"]), Handler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # Avoid reverse DNS on the bind path.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Do not print tracebacks with request data.
        self.app.log_event("server.request", status="transport_error")


def _query(params, required=(), optional=()):
    if not set(required) <= params.keys() <= set(required) | set(optional):
        raise CmdError(400, "INVALID_REQUEST")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_error(self, code, *args):
        self._error(405 if code == 501 else code, "METHOD_REFUSED" if code == 501 else "INVALID_REQUEST")

    def _expire_socket(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def handle(self):
        self.app = self.server.app
        self.sent = self.unread = False
        seconds = self.app.limits["request_seconds"]
        self.connection.settimeout(seconds)
        self.timer = Timer(seconds + self.app.drain[1], self._expire_socket)
        self.timer.start()
        try:
            self.handle_one_request()
        finally:
            self.timer.cancel()

    def _headers(self, status, media, size=None, cookie=None):
        self.sent = True
        self.send_response(status)
        self.send_header("Content-Type", media + "; charset=utf-8")
        if size is not None:
            self.send_header("Content-Length", str(size))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

    def _send(self, payload, status=200, media="application/json", cookie=None):
        raw = payload if isinstance(payload, bytes) else canonical(payload)
        self._headers(status, media, len(raw), cookie)
        self.wfile.write(raw)

    def _error(self, status, code):
        if not self.sent:
            if self.unread:
                self.unread = False
                web.drain_rejected_post(self, self.app.drain)
            self._send({"code": code, "trace_id": secrets.token_hex(12)}, status)

    def _guard(self):
        headers = self.headers
        hosts = [self.app.host]
        if any(len(headers.get_all(key)) != 1 for key in headers):
            raise CmdError(403, "DUPLICATE_HEADER")
        protocol.guard_host(headers, self.app.port, hosts)
        protocol.guard_fetch_site(headers)
        if self.command == "POST" or "Origin" in headers:
            protocol.guard_origin(headers, self.app.port, hosts)
        if "Transfer-Encoding" in headers or "Expect" in headers:
            raise CmdError(400, "INVALID_FRAMING")
        if self.command == "GET" and "Content-Length" in headers:
            raise CmdError(400, "INVALID_FRAMING")
        parsed = urlsplit(self.path)
        if (parsed.scheme or parsed.netloc or parsed.fragment or "%" in parsed.path
                or not self.path.startswith("/") or self.requestline.split()[1].startswith("//")):
            raise CmdError(400, "INVALID_REQUEST")
        pairs = parse_qsl(parsed.query, strict_parsing=True, errors="strict", max_num_fields=5)
        if len(dict(pairs)) != len(pairs):
            raise CmdError(400, "DUPLICATE_QUERY")
        return parsed.path, dict(pairs)

    def _body(self):
        if not re.fullmatch(r"application/json(?:;\s*charset=utf-8)?",
                            self.headers.get("Content-Type", ""), re.I):
            raise CmdError(415, "JSON_REQUIRED")
        length = self.headers.get("Content-Length")
        if length is None:
            raise CmdError(411, "LENGTH_REQUIRED")
        if not re.fullmatch("[1-9][0-9]*", length):
            raise CmdError(400, "INVALID_FRAMING")
        size = protocol.guard_size(self.headers, self.app.limits["max_body_bytes"])
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise CmdError(400, "SHORT_BODY")
        self.unread = False
        return strict_object(raw)

    def _post(self, path, params):
        _query(params)
        if path == "/api/session":
            if self._body():
                raise CmdError(400, "INVALID_REQUEST")
            data, cookie = self.app.auth.open(self.headers)
            return self._send(data, cookie=cookie)
        match = PANE.fullmatch(path)
        if path == "/api/launch":
            pane, action = "", "launch"
        elif match and match[2] != "output":
            pane, action = match.groups()
        else:
            raise CmdError(404, "NOT_FOUND")
        page = self.app.auth.authenticate(self.headers)
        data = self.app.dispatch(page, pane, action, self._body())
        self._send(data, 201 if action == "launch" else 200)

    def _get(self, path, params):
        app = self.app
        match = PANE.fullmatch(path)
        if path == "/api/graph/node":
            _query(params, ["id"], ["revision"])
        elif path == "/api/stream/terminal":
            _query(params, ["id", "birth"], ["after", "mode"])
        elif match and match[2] == "output":
            _query(params, ["birth"], ["after"])
        else:
            _query(params)
        if path == "/" or path.startswith("/assets/"):
            key = "pwos_cmd.html" if path == "/" else path.removeprefix("/assets/")
            if key not in app.assets or path != "/" and key.endswith(".html"):
                raise CmdError(404, "NOT_FOUND")
            media = {"css": "text/css", "js": "text/javascript", "html": "text/html"}
            return self._send(app.assets[key], media=media[key.rpartition(".")[2]])
        if path == "/api/version":
            return self._send(app.version())
        if path == "/api/health":
            data = app.health()
            return self._send(data, 200 if data["ready"] else 503)
        page = app.auth.authenticate(self.headers)
        if path == "/api/flow/status":
            return self._send(app.flow_status())
        if path == "/api/graph":
            return self._send(app.graph.public())
        if path == "/api/graph/node":
            node_id = params["id"]
            graph = app.graph
            if not re.fullmatch(r"[a-zA-Z0-9:_-]{1,96}", node_id):
                raise CmdError(400, "INVALID_REQUEST")
            if params.get("revision", graph.revision) != graph.revision:
                raise CmdError(409, "STALE_GRAPH")
            node = graph.inspect(node_id)
            if node is None:
                raise CmdError(404, "NOT_FOUND")
            return self._send(node)
        if path == "/api/panes":
            return self._send({"panes": app.terminals.panes(page)})
        if path == "/api/stream/terminal" or match and match[2] == "output":
            pane = match[1] if match else params["id"]
            mode = params.get("mode", "poll" if match else "sse")
            last = self.headers.get("Last-Event-ID")
            if (mode not in ("poll", "sse") or last is not None and "after" in params
                    and last != params["after"]):
                raise CmdError(400, "INVALID_REQUEST")
            after = protocol.parse_resume_cursor(params.get("after"), last)
            if mode == "poll":
                return self._send(app.terminals.output(pane, params["birth"], after))
            return self._stream(page, pane, params["birth"], after)
        raise CmdError(404, "NOT_FOUND")

    def _stream(self, page, pane, birth, after):
        if not self.server.streams.acquire(blocking=False):
            raise CmdError(429, "CAPACITY")
        try:
            heartbeat = 0
            while not self.app.stopping.is_set():
                self.app.auth.check(page)
                data = self.app.terminals.output(pane, birth, after)
                if not self.sent:
                    self._headers(200, "text/event-stream")
                    self.timer.cancel()
                for event in data["events"]:
                    self.wfile.write(protocol.sse_frame(event, event=event["kind"], event_id=event["seq"]))
                if data["closed"]:
                    return
                after = data["next"]
                if monotonic() >= heartbeat:
                    self.wfile.write(b": alive\n\n")
                    heartbeat = monotonic() + self.app.limits["heartbeat_seconds"]
                self.app.stopping.wait(0.05)
        finally:
            self.server.streams.release()

    def _route(self):
        self.close_connection = True
        self.unread = self.command == "POST"
        try:
            path, params = self._guard()
            if self.command == "POST":
                self._post(path, params)
            else:
                self._get(path, params)
        except (CmdError, protocol.CockpitRefusal) as exc:
            self._error(exc.status, exc.code)
        except (ValueError, RecursionError):
            self._error(400, "INVALID_REQUEST")
        except TimeoutError:
            self._error(408, "READ_TIMEOUT")
        except ConnectionError:
            pass
        except Exception:
            self._error(500, "INTERNAL_ERROR")

    do_POST = do_GET = _route
