# SPDX-License-Identifier: Apache-2.0
"""A tiny loopback HTTP reader. The owner thread publishes only synthetic data."""

import json
import socket
from dataclasses import asdict, dataclass
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from patchwork_os.class_flow import FlowComponentBase, FlowContext, SharedStateStore


@dataclass(frozen=True)
class Link:
    source: str
    target: str


class Backend(FlowComponentBase):
    def initialize(self):
        state = SharedStateStore()
        ctx = FlowContext()
        ctx.put_obj("link", Link("index.md", "example.py"), producer="catalog")
        link = ctx.for_actor(self.name).require_obj("link", Link)
        state.set_snapshot("/graph", {"edges": [asdict(link)]})
        state.set_snapshot("/health", {"ready": True})
        view = state.read_only()

        class Reader(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                doc = view.get_snapshot(self.path)
                data = json.dumps(doc).encode("utf-8")
                self.send_response(200 if doc else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        host = socket.inet_ntoa(socket.INADDR_LOOPBACK.to_bytes(4, "big"))
        self.http = HTTPServer((host, 0), Reader)
        self.add_cleanup(self.http.server_close)
        thread = Thread(target=self.http.serve_forever, args=(0.05,))
        thread.start()
        self.add_cleanup(thread.join)
        self.add_cleanup(self.http.shutdown)

    def read(self, path):
        client = HTTPConnection(*self.http.server_address, timeout=2)
        try:
            client.request("GET", path)
            response = client.getresponse()
            if response.status != 200:
                raise RuntimeError("request failed")
            return json.load(response)
        finally:
            client.close()


def main():
    with Backend("reader") as backend:
        if not backend.read("/health")["ready"] or len(backend.read("/graph")["edges"]) != 1:
            raise RuntimeError("missing data")
    if backend.http.fileno() != -1:
        raise RuntimeError("listener still open")
    print(json.dumps({"ok": True, "requests": 2, "closed": True}))


if __name__ == "__main__":
    main()
