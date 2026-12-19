# SPDX-License-Identifier: Apache-2.0
"""Local command console. Configure, initialize, measure and run one workspace."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import asdict, dataclass
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import threading

from . import code_graph, harness_audit, web
from ._cmd_files import (PACKAGE, VENDOR, confined, initialize_state, measure, paths,
                         read_assets, version, ownership)
from ._cmd_graph import KnowledgeMapService, GraphSnapshot, SourceSet
from ._cmd_http import AuthState, Listener
from ._cmd_panes import CmdError, TerminalPaneManager
from .class_flow import ComponentRegistry, FlowComponentBase, FlowContext, LoggableBase, SharedStateStore
from .cockpit_v2_runtime import validate_bind_host
from .config_loader import (ConfigRefusal, add_three_layer_cli_arguments, read_json_object,
                            resolve_locked_config)
from .fs_safety import atomic_write_bytes

LOCKS = {"schema_version", "kind", "security_locked_keys", "host", "state_dir",
         "roots", "profiles", "read_only", "vendor", "limits", "post_drain"}
LIMITS = {"max_body_bytes", "request_seconds", "max_handlers", "max_streams", "queue_depth",
          "max_panes", "grant_seconds", "page_seconds", "max_pages", "max_key_bytes",
          "max_scrollback_bytes", "ring_records", "chunk_bytes", "heartbeat_seconds",
          "poll_ms", "fit_ms", "max_files", "max_file_bytes", "max_source_bytes",
          "max_nodes", "max_edges", "max_trace_events", "max_retained_runs", "closed_panes", "shutdown_seconds"}


def _check(condition, code="INVALID_CONFIG"):
    if not condition:
        raise ConfigRefusal(code)


def _validate(cfg):
    keys = cfg.keys() - {"_config_provenance"}
    _check(keys == LOCKS | {"port"}, "UNKNOWN_SCHEMA_KEY")
    _check(type(cfg["schema_version"]) is int and cfg["schema_version"] == 1)
    _check(LOCKS <= set(cfg["security_locked_keys"]) <= keys, "LOCKS_REQUIRED")
    _check(isinstance(cfg["host"], str) and cfg["host"] in ("localhost", validate_bind_host("localhost")))
    _check(cfg["read_only"] is True)
    _check(type(cfg["port"]) is int and 0 <= cfg["port"] <= 65535)
    _check(isinstance(cfg["roots"], dict) and cfg["roots"].keys() == {"wiki", "code"})
    _check(cfg["profiles"] in (["echo-worker"], ["echo-worker", "pty-echo"]), "PROFILE_REFUSED")
    vendor = cfg["vendor"]
    _check(isinstance(vendor, dict) and (not vendor or vendor.keys() == set(VENDOR)))
    _check(all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in vendor.values()))
    limits = cfg["limits"]
    _check(isinstance(limits, dict) and limits.keys() == LIMITS | {"cols", "rows"})
    _check(all(type(limits[k]) is int and 0 < limits[k] <= 2**30 for k in LIMITS))
    for key in ("cols", "rows"):
        pair = limits[key]
        _check(isinstance(pair, list) and len(pair) == 2 and all(type(n) is int for n in pair)
               and 0 < pair[0] <= pair[1] <= 65535)
    _check(limits["max_streams"] < limits["max_handlers"] <= 256)
    _check(limits["request_seconds"] <= 60 and limits["shutdown_seconds"] <= 60)
    _check(limits["max_retained_runs"] <= 1000 and limits["max_panes"] <= 128)
    _check(limits["max_key_bytes"] <= limits["max_body_bytes"] <= 1048576)
    _check(limits["chunk_bytes"] <= limits["max_scrollback_bytes"] <= 16777216)
    size, seconds = web.post_drain_limits(cfg["post_drain"])
    _check(cfg["post_drain"].keys() == {"max_bytes", "timeout_seconds"})
    _check(limits["max_body_bytes"] <= size <= 4194304 and seconds <= limits["request_seconds"])


def load_config(config_json, input_json=None, set_pairs=(), *, root=None):
    if not config_json:
        raise ConfigRefusal("CONFIG_REQUIRED")
    base = read_json_object(config_json, "config_json")
    layer = read_json_object(input_json, "input_json")
    cfg = resolve_locked_config(base, layer, set_pairs, expected_kind="pwos-cmd-config")
    _check("_config_provenance" not in base and layer.keys() <= {"port"}, "UNKNOWN_SCHEMA_KEY")
    _validate(base)
    if "port" in layer:
        _validate({**base, **layer})
    _check(len(set_pairs or ()) <= 1, "DUPLICATE_OVERRIDE")
    _validate(cfg)
    paths(Path(root or Path.cwd()).resolve(), cfg)
    return cfg


@dataclass(frozen=True)
class LaunchProfile:
    name: str


@dataclass(frozen=True)
class PaneOpened:
    metadata: dict


@dataclass(frozen=True)
class RunReport:
    revision: str
    count: int


class FlowStatusService(FlowComponentBase):
    def describe(self, actor):
        graph = actor.require_obj("graph", GraphSnapshot)
        actor.put_obj("report", RunReport(graph.revision, len(graph.nodes)))

    def observe(self, actor):
        opened = actor.require_obj("opened", PaneOpened)
        if not opened.metadata["read_only"]:
            raise RuntimeError("unexpected initial control")


class PwosCmdServer(FlowComponentBase):
    """Own the listener and all its workers until the context exits."""

    def __init__(self, config, *, root=None):
        self.root = Path(root or Path.cwd()).resolve()
        cfg = {k: v for k, v in config.items() if k != "_config_provenance"}
        cfg = load_config(cfg, root=self.root)
        super().__init__(config=cfg, registry=ComponentRegistry())
        self.host = validate_bind_host(self.config["host"])
        self.limits = self.config["limits"]
        self.drain = web.post_drain_limits(cfg["post_drain"])
        self.dirs = paths(self.root, self.config)
        self.state_dir = self.dirs["state"]
        self.stopping = threading.Event()
        self._slots = threading.BoundedSemaphore(self.limits["queue_depth"])

    def initialize(self):
        stack = ExitStack()
        self.add_cleanup(stack.close)
        stack.enter_context(ownership(self.state_dir))
        self.assets = read_assets(self.root, self.config)
        self.measured = measure(self.assets)
        if not self.version()["deploy_stamp_ok"]:
            raise ValueError("initialize deployment first")
        log = confined(self.state_dir, "class_flow.jsonl")
        # A fresh bounded trace per deployment session. Never reopen a linked target.
        atomic_write_bytes(log, b"")
        opts = dict(config=self.config, registry=self.registry, jsonl_path=log)
        self.mapper = stack.enter_context(KnowledgeMapService(**opts))
        self.status = stack.enter_context(FlowStatusService(**opts))
        self.terminals = stack.enter_context(TerminalPaneManager(state_dir=self.state_dir, **opts))
        self.auth = AuthState(self.limits, self.terminals.revoke_page)
        self._writer = stack.enter_context(ThreadPoolExecutor(1, thread_name_prefix="cmd-owner"))
        self._writer.submit(self._bootstrap).result()
        if os.name == "posix":
            token = confined(self.state_dir, "api.token")
            atomic_write_bytes(token, self.auth.token.encode() + b"\n")
            stack.callback(token.unlink, missing_ok=True)
        self.listener = Listener(self)
        stack.callback(self.listener.server_close)
        self.port = self.listener.server_port
        self.url = f"http://{self.host}:{self.port}"
        thread = threading.Thread(target=self.listener.serve_forever, args=(0.05,), name="cmd-http")
        thread.start()
        stack.callback(thread.join)
        stack.callback(self.listener.shutdown)
        stack.callback(self.stopping.set)

    def _bootstrap(self):
        maximum = self.limits["max_retained_runs"]
        self._events = 0
        self.store = SharedStateStore(capacities={"runs": maximum})
        self.state_view = self.store.read_only()
        ctx = FlowContext()
        server = ctx.for_actor(self.name)
        server.put_obj("sources", SourceSet(self.dirs["wiki"], self.dirs["code"]))
        self.mapper.scan(ctx.for_actor(self.mapper.name))
        self.status.describe(ctx.for_actor(self.status.name))
        report = server.require_obj("report", RunReport)
        if not report.count:
            raise ValueError("empty knowledge map")
        self._publish(ctx)

    def _publish(self, ctx):
        lineage = [asdict(edge) for edge in ctx.lineage()]
        run = dict(run_id=ctx.run_id, trace_id=ctx.trace_id, lineage=lineage,
                   reads=ctx.reads(), flow_status="SUCCEEDED")
        self.store.append_record("runs", run)
        runs = self.state_view.get_records("runs")
        actors = (self.name, self.mapper.name, self.status.name, self.terminals.name)
        self.graph = self.mapper.project(actors, runs)
        self.store.set_snapshot("flow", dict(run_id=ctx.run_id, flow_status=run["flow_status"],
                                             evicted_runs=self.terminals.launched_count + 1 - len(runs),
                                             lineage=[edge for r in runs for edge in r["lineage"]],
                                             revision=self.graph.revision))
        for read in ctx.reads():
            self._event("context.get", **read, trace_id=ctx.trace_id, tier="A",
                        py_type=lineage[read["binding"] - 1]["type_name"])

    def _event(self, kind, **fields):
        # No request bodies, input, output or exception strings reach this sink.
        self._events += 1
        if self._events <= self.limits["max_trace_events"]:
            self.status.log_event(kind, state_version=self.store.version, **fields)

    def _launch(self, body):
        if body.keys() != {"profile"} or body["profile"] not in self.config["profiles"]:
            raise CmdError(403, "PROFILE_REFUSED")
        ctx = FlowContext()
        owner = ctx.for_actor(self.name)
        manager = ctx.for_actor(self.terminals.name)
        owner.put_obj("profile", LaunchProfile(body["profile"]))
        profile = manager.require_obj("profile", LaunchProfile)
        manager.put_obj("opened", PaneOpened(self.terminals.launch(profile.name)))
        self.status.observe(ctx.for_actor(self.status.name))
        opened = owner.require_obj("opened", PaneOpened)
        self._publish(ctx)
        return opened.metadata

    def _apply(self, page, pane, action, body):
        if self.stopping.is_set():
            raise CmdError(503, "UNAVAILABLE")
        disposal = action == "close" or action == "control" and body.get("action") == "revoke"
        if not disposal and not self.version()["deploy_stamp_ok"]:
            raise CmdError(503, "RESTART_REQUIRED")
        self.auth.check(page)
        if action == "launch":
            return self._launch(body)
        result = self.terminals.act(pane, action, body, page)
        if action in ("control", "resize", "close"):
            self.store.set_snapshot("panes", self.terminals.panes(""))
            self._event("pane." + action)
        return result

    def dispatch(self, page, pane, action, body):
        if not self._slots.acquire(blocking=False):
            raise CmdError(429, "CAPACITY")
        try:
            future = self._writer.submit(self._apply, page, pane, action, body)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(lambda _: self._slots.release())
        try:
            return future.result(self.limits["request_seconds"])
        except TimeoutError:
            future.cancel()
            raise CmdError(503, "OUTCOME_UNCERTAIN") from None

    def version(self):
        return version(self.state_dir, self.measured)

    def flow_status(self):
        return dict(self.state_view.get_snapshot("flow"), components=self.registry.status_all(),
                    trace_dropped=max(0, self._events - self.limits["max_trace_events"]),
                    state_version=self.state_view.version)

    def health(self):
        report = self.version()
        flow = self.state_view.get_snapshot("flow")
        return dict(ready=self.ready and report["deploy_stamp_ok"], run_id=flow["run_id"],
                    flow_status=flow["flow_status"], stamp_status=report["stamp_status"],
                    profiles=self.config["profiles"], vendor=bool(self.config["vendor"]),
                    components=len(self.registry.list_components()),
                    **{k: self.limits[k] for k in ("cols", "rows", "max_key_bytes", "poll_ms", "fit_ms")})


def doctor(cfg, root):
    """Read-only. A missing initial stamp is a warning until strict mode."""
    dirs = paths(root, cfg)
    _validate(cfg)
    checks = {"python": sys.version_info >= (3, 11), "config": True,
              "loopback": validate_bind_host(cfg["host"]) == validate_bind_host("localhost"),
              "roots": all(dirs[k].is_dir() for k in ("wiki", "code")),
              "worker": Path(sys.executable).is_file() and (PACKAGE / "_echo_worker.py").is_file()}
    state = dirs["state"]
    size, timeout = web.post_drain_limits(cfg["post_drain"])
    checks["http_bounds"] = size >= cfg["limits"]["max_body_bytes"] and timeout > 0
    with closing(sqlite3.connect(":memory:")) as db:
        fts5 = code_graph.fts5_available(db)
    # The map uses the pure extractors. Report FTS support independently.
    buffer = io.StringIO()
    with LoggableBase("probe", stream=buffer) as probe:
        probe.log_event("lifecycle.init")
    checks["class_flow_sink"] = not probe.logger.handlers and len(buffer.getvalue().splitlines()) == 1
    budget = harness_audit.audit_skill_description_budget(PACKAGE / "resources/skills")
    checks["skill_budget"] = budget["within_budget"] and budget["skill_count"] > 0
    checks["private_state"] = (not state.exists() or state.is_dir() and
                               (os.name != "posix" or state.stat().st_uid == os.geteuid()
                                and not state.stat().st_mode & 0o077))
    pty = os.name == "posix" and all(importlib.util.find_spec(k) for k in ("pty", "termios"))
    checks["adapters"] = "pty-echo" not in cfg["profiles"] or pty
    try:
        assets = read_assets(root, cfg)
        checks["assets"] = not any(re.search(rb"https?:|@import|unsafe-inline", data, re.I)
                                   for name, data in assets.items() if name.startswith("pwos_cmd"))
        stamp = version(state, measure(assets))
    except (OSError, ValueError):
        checks["assets"] = False
        stamp = {"stamp_status": "unverified", "deploy_stamp_ok": False}
    try:
        imports = harness_audit.audit_zero_telemetry_imports(PACKAGE)
        checks["telemetry_imports"] = imports["valid"] and imports["files_scanned"] > 0
    except (OSError, SyntaxError, ValueError):
        checks["telemetry_imports"] = False
    try:
        with KnowledgeMapService(config=cfg) as mapper:
            ctx = FlowContext()
            ctx.put_obj("sources", SourceSet(dirs["wiki"], dirs["code"]), producer="doctor")
            mapper.scan(ctx.for_actor(mapper.name))
            graph = ctx.require_obj("graph", GraphSnapshot)
            checks["graph"] = bool(graph.nodes)
    except (ValueError, OSError, RecursionError):
        checks["graph"] = False
    checks["stamp"] = stamp["stamp_status"] in ("absent", "verified")
    return dict(checks=checks, port=cfg["port"], pty_available=pty, fts5_available=fts5,
                renderer="xterm" if cfg["vendor"] else "builtin", **stamp)


def serve(cfg, root):
    stop = threading.Event()
    with ExitStack() as stack:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(sig, lambda *_: stop.set())
            stack.callback(signal.signal, sig, previous)
        with PwosCmdServer(cfg, root=root) as app:
            if os.name == "nt":
                # File modes on Windows do not establish an owner-only ACL.
                with open("CONOUT$", "w", encoding="ascii") as console:
                    print("Console access token", app.auth.token, file=console)
            print(app.url, flush=True)
            stop.wait()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pwos cmd", description=__doc__, allow_abbrev=False)
    add_three_layer_cli_arguments(parser)
    parser.add_argument("verb", choices=("doctor", "init", "serve", "smoke"))
    parser.add_argument("--restamp", action="store_true")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--json", action="store_true", help="JSON is the default for receipts")
    args = parser.parse_args(argv)
    root = Path.cwd()
    try:
        _check(not args.restamp or args.verb == "init", "RESTAMP_INIT_ONLY")
        _check(not args.strict or args.verb == "doctor", "STRICT_DOCTOR_ONLY")
        cfg = load_config(args.config_json, args.input_json, args.manual_set, root=root)
    except (OSError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        print(json.dumps({"ok": False, "code": getattr(exc, "code", "INVALID_CONFIG")}), file=sys.stderr)
        return 2
    try:
        if args.verb == "serve":
            serve(cfg, root)
            return 0
        if args.verb == "doctor":
            result = doctor(cfg, root)
            result["ok"] = all(result["checks"].values()) and (not args.strict or result["deploy_stamp_ok"])
        elif args.verb == "init":
            result = dict(initialize_state(cfg, root, restamp=args.restamp), ok=True)
        else:
            from ._cmd_smoke import smoke
            result = smoke(cfg)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["ok"] else 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"ok": False, "code": getattr(exc, "code", "CHECK_WORKSPACE_OR_STAMP")}),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
