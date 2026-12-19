# SPDX-License-Identifier: Apache-2.0
"""Loopback-only cockpit, with origin and per-workspace token checks."""
import io
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from threading import TIMEOUT_MAX
from urllib.parse import urlsplit
from .config_loader import ConfigRefusal
from .domain_cmd_store import load_config
from .runtime_backend import LocalRuntimeBackend, RUNTIMES


def post_drain_limits(config):
    """Validate the shared byte and wall-clock budgets before starting a listener."""
    if not isinstance(config, dict):
        raise ConfigRefusal("POST_DRAIN_INVALID")
    size, seconds = config.get("max_bytes"), config.get("timeout_seconds")
    if (type(size) is not int or size <= 0 or type(seconds) not in (int, float)
            or not 0 < seconds <= TIMEOUT_MAX):
        raise ConfigRefusal("POST_DRAIN_INVALID")
    return size, seconds


def drain_rejected_post(handler, limits):
    """Discard unread request data before close, bounded even for a stalled sender."""
    handler.close_connection = True
    remaining, seconds = limits
    lengths = handler.headers.get_all("Content-Length", [])
    if len(lengths) == 1 and lengths[0].isascii() and lengths[0].isdigit():
        try:
            remaining = min(remaining, int(lengths[0]))
        except ValueError:
            pass  # An overlong decimal length still gets only the configured cap.
    deadline = time.monotonic() + seconds
    sock = handler.connection
    original_timeout = sock.gettimeout()
    try:
        while remaining:
            budget = deadline - time.monotonic()
            if budget <= 0:
                break
            sock.settimeout(budget)
            chunk = handler.rfile.read1(min(remaining, io.DEFAULT_BUFFER_SIZE))
            if not chunk:
                break
            remaining -= len(chunk)
    except OSError:
        pass  # A peer close or read timeout must not replace the original refusal.
    finally:
        sock.settimeout(original_timeout)


def serve(root, port=8765, *, config_json=None, input_json=None, set_pairs=None):
    cfg = load_config(config_json, input_json, set_pairs)
    drain_limits = post_drain_limits(cfg.get("post_drain"))
    max_body = cfg.get("max_body_bytes")
    if type(max_body) is not int or max_body <= 0:
        raise ConfigRefusal("MAX_BODY_INVALID")
    backend = LocalRuntimeBackend(Path(root))
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass
        def send_json(self, value, status=200):
            raw = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8')
            self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def authorized(self):
            host = self.headers.get('Host','')
            expected = f'127.0.0.1:{self.server.server_port}'
            origin = self.headers.get('Origin')
            return host == expected and (origin is None or origin == 'http://' + expected) and self.headers.get('X-PWOS-Token') == backend.owner['api_token']
        def do_GET(self):
            if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}':
                self.send_error(403); return
            path = urlsplit(self.path).path
            if path == '/':
                raw = files('patchwork_os').joinpath('assets/index.html').read_bytes().replace(b'__TOKEN__', backend.owner['api_token'].encode())
                self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
            if not self.authorized(): self.send_error(403); return
            try:
                if path == '/api/config': result = {name: backend.probe(name) for name in RUNTIMES}
                elif path == '/api/runs': result = backend.list_runs()
                elif path.startswith('/api/collect/'): result = backend.collect(path.removeprefix('/api/collect/'))
                else: self.send_error(404); return
                self.send_json(result)
            except (OSError, ValueError, KeyError) as exc: self.send_json({'error':str(exc)},400)
        def do_POST(self):
            if not self.authorized():
                drain_rejected_post(self, drain_limits)
                self.send_error(403)
                return
            unread = True
            try:
                length = int(self.headers.get('Content-Length','0'))
                if length < 1 or length > max_body: raise ValueError('INVALID_BODY_SIZE')
                raw = self.rfile.read(length)
                unread = False
                body = json.loads(raw)
                if not isinstance(body,dict): raise ValueError('JSON_OBJECT_REQUIRED')
                if self.path == '/api/attach-external':
                    if body: raise ValueError('INVALID_FIELDS')
                    result = backend.attach_external()
                elif self.path == '/api/run':
                    allowed = {'runtime','prompt','model','effort','mode','submission_id'}
                    if set(body) - allowed: raise ValueError('UNKNOWN_FIELD')
                    result = backend.launch(**body)
                elif self.path == '/api/input':
                    if set(body) != {'run_id', 'text'}: raise ValueError('INVALID_FIELDS')
                    result = backend.terminal_input(body['run_id'], body['text'])
                elif self.path == '/api/close':
                    if set(body) != {'run_id'}: raise ValueError('INVALID_FIELDS')
                    result = backend.close(body['run_id'])
                else: self.send_error(404); return
                self.send_json(result)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                if unread:
                    drain_rejected_post(self, drain_limits)
                self.send_json({'error':str(exc)},400)
    with ThreadingHTTPServer(('127.0.0.1',port),Handler) as server:
        print(f'http://127.0.0.1:{server.server_port}',flush=True)
        server.serve_forever()
