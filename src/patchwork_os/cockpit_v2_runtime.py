# SPDX-License-Identifier: Apache-2.0
"""Loopback-only Cockpit v2 control-plane skeleton (pure stdlib, zero external assets).

Generalized subsystems, each usable on its own and wired together by :class:`CockpitRuntime`:

* **Loopback HTTP guards** - bind only to loopback (``NON_LOOPBACK_BIND_REFUSED``); every
  request passes Host / size / Origin / Fetch-Site / auth / CSRF guards in a fixed order and
  every POST body is checked against a closed schema.  Responses carry ``no-store``,
  ``nosniff``, ``no-referrer`` and a CSP whose ``script-src`` names the SHA-256 of the single
  inline script of ``assets/cockpit_v2.html`` (computed at serve time).
* **Pull-only mailbox** - a hash-chained ``bus.jsonl`` (via :mod:`patchwork_os.hash_chain_ledger`)
  with idempotent keys, reply-depth limit, ping-pong freeze, rate and inbox limits.  GET
  routes never write, never type into a terminal and never start a process; agents poll.
* **Live-pane worktree ownership guard** - a pure decision table
  (:func:`decide_worktree_reclaim`) plus a thin executor that re-checks the pane inventory
  immediately before deletion.  Anything uncertain fails closed (``check_failed``).
* **SSE framing** - latest-only ``state`` band plus a capped FIFO band for typed frames and
  a validated resume cursor ``max(after, Last-Event-ID)``.
* **Cross-OS keybinding contract** - one chord table (default Ctrl+Shift+C / Ctrl+Shift+V /
  Alt+V) normalized by physical key code with a fixed modifier order.
* **Surface SSoT registry** - one reducer decides which surface (home / live / ended /
  replay) is visible; it emits only on change.
* **Quarry 5-axis ROI radar** - Decimal-validated option scores, radar geometry, and a
  two-phase choice (elevate is client-only; ``select`` writes a choice row and a decision row).
* **Hybrid DOM + VLA verification** - a DOM PASS is never a visual PASS; a visual PASS needs
  a structurally valid PNG plus an independent pixel readback bound to its SHA-256.

CLI (``config-json < input-json < --set``)::

    python -m patchwork_os.cockpit_v2_runtime --config-json config/cockpit_v2.example.json plan
    python -m patchwork_os.cockpit_v2_runtime --config-json ... selftest
    python -m patchwork_os.cockpit_v2_runtime --config-json ... keymap --platform all
    python -m patchwork_os.cockpit_v2_runtime --config-json ... serve

Exit codes: 0 ok, 1 selftest check failed, 2 refused.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zlib
from collections import deque
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files as package_files
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlsplit

from .cockpit_contracts import HEX_REV_RE, ContractRefusal, launch_capacity
from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config
from .fs_safety import SafetyError, assert_path_confined_no_symlink, atomic_write_bytes
from .hash_chain_ledger import HashChainLedger, LedgerError, canonical_bytes
from .web import drain_rejected_post, post_drain_limits

CONFIG_KIND = "pwos-cockpit-v2-config"
AUTHORITY = "observe_and_steer_bounded"
ASSET_NAME = "assets/cockpit_v2.html"
DEPLOY_STAMP = Path(".deploy-version.json")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class CockpitRefusal(ValueError):
    """Fail-closed refusal with a stable code and an HTTP status for the server layer."""

    def __init__(self, code: str, detail: str = "", status: int = 400) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.status = status


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def load_config(
    config_json: Any,
    input_json: Any = None,
    set_pairs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Resolve and validate the cockpit configuration (fail closed on any contract break)."""
    cfg = resolve_locked_config(config_json, input_json, set_pairs, expected_kind=CONFIG_KIND)
    if cfg.get("authority") != AUTHORITY:
        raise CockpitRefusal("AUTHORITY_INVALID", str(cfg.get("authority")))
    validate_bind_host(str(cfg["server"]["host"]))
    validate_keybindings(cfg["keybindings"])
    axes = cfg["quarry"]["axes"]
    total = sum(Decimal(str(a["weight_pct"])) for a in axes)
    if total != Decimal(100) or len({a["id"] for a in axes}) != len(axes) or len(axes) < 3:
        raise CockpitRefusal("QUARRY_AXES_INVALID", f"weights sum {total}, axes {len(axes)}")
    if cfg["auth"]["mode"] not in ("strict", "trusted_loopback"):
        raise CockpitRefusal("AUTH_MODE_INVALID", str(cfg["auth"]["mode"]))
    inbox_page_bounds(cfg["bus"])
    if cfg.get("running_revision") is not None:
        _check_revision(cfg["running_revision"])
    capacity = cfg.get("launch_capacity")
    if not isinstance(capacity, Mapping):
        raise CockpitRefusal("LAUNCH_CAPACITY_INVALID")
    try:
        launch_capacity(max_sessions=capacity.get("max_sessions"), live_sessions=0)
    except ContractRefusal as exc:
        raise CockpitRefusal(exc.code) from exc
    port = cfg["server"].get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise CockpitRefusal("PORT_INVALID", str(port))
    post_drain_limits(cfg["server"].get("post_drain"))
    state_dir = cfg["server"].get("state_dir")
    if not isinstance(state_dir, str) or not state_dir.strip():
        raise CockpitRefusal("STATE_DIR_INVALID", str(state_dir))
    re.compile(cfg["worktree"]["session_name_pattern"])
    return cfg


def _positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def inbox_page_bounds(bus_cfg: Mapping[str, Any]) -> Tuple[int, int]:
    """Return ``(default, max)`` inbox page sizes from the one ``bus`` config section.

    ``inbox_page_default`` is the size used when a caller omits ``limit`` (Python API and
    HTTP alike); it is capped at ``inbox_page_max`` so narrowing the maximum never turns an
    omitted ``limit`` into a refusal.
    """
    page_max = _positive_int(bus_cfg.get("inbox_page_max"))
    page_default = _positive_int(bus_cfg.get("inbox_page_default"))
    if page_max is None or page_default is None:
        raise CockpitRefusal("BUS_PAGE_INVALID", "inbox_page_default and inbox_page_max must be positive integers")
    return min(page_default, page_max), page_max


# ---------------------------------------------------------------------------
# Loopback and request guards
# ---------------------------------------------------------------------------

def validate_bind_host(host: str) -> str:
    """Return the concrete loopback address to bind, or refuse ``NON_LOOPBACK_BIND_REFUSED``."""
    if host == "localhost":
        return "127.0.0.1"
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        raise CockpitRefusal("NON_LOOPBACK_BIND_REFUSED", host or "<empty>", 400) from None
    if not ip.is_loopback:
        raise CockpitRefusal("NON_LOOPBACK_BIND_REFUSED", host, 400)
    return str(ip)


def allowed_host_values(port: int, allowed_hosts: Iterable[str]) -> set[str]:
    values: set[str] = set()
    for host in allowed_hosts:
        values.add(f"[{host}]:{port}" if ":" in host else f"{host}:{port}")
    return values


def single_header(headers: Any, name: str) -> Optional[str]:
    """Return a header value only when it appears exactly once (duplicates count as absent)."""
    if hasattr(headers, "get_all"):
        values = headers.get_all(name) or []
    else:
        values = [v for k, v in dict(headers).items() if k.lower() == name.lower()]
    return values[0] if len(values) == 1 else None


def guard_host(headers: Any, port: int, allowed_hosts: Iterable[str]) -> None:
    if single_header(headers, "Host") not in allowed_host_values(port, allowed_hosts):
        raise CockpitRefusal("HOST_REFUSED", status=403)


def guard_size(headers: Any, max_body_bytes: int) -> int:
    raw = single_header(headers, "Content-Length")
    if raw is None or not raw.isascii() or not raw.isdigit():
        raise CockpitRefusal("LENGTH_REQUIRED", status=411)
    try:
        size = int(raw)
    except ValueError:
        raise CockpitRefusal("BODY_TOO_LARGE", status=413) from None
    if size > max_body_bytes:
        raise CockpitRefusal("BODY_TOO_LARGE", f"{size}>{max_body_bytes}", 413)
    return size


def guard_origin(headers: Any, port: int, allowed_hosts: Iterable[str]) -> None:
    origin = single_header(headers, "Origin")
    allowed = {"http://" + v for v in allowed_host_values(port, allowed_hosts)}
    if origin not in allowed:
        raise CockpitRefusal("ORIGIN_REFUSED", status=403)


def guard_fetch_site(headers: Any, *, require_present: bool = False,
                     allowed: Iterable[str] = ("same-origin", "none")) -> None:
    site = single_header(headers, "Sec-Fetch-Site")
    if site is None:
        if require_present:
            raise CockpitRefusal("FETCH_SITE_REFUSED", "missing", 403)
        return
    if site not in set(allowed):
        raise CockpitRefusal("FETCH_SITE_REFUSED", site, 403)


BODY_SCHEMAS: Dict[str, Dict[str, Tuple[type, bool]]] = {
    "/api/bus/send": {"to": (str, True), "kind": (str, True), "body": (str, True),
                      "key": (str, False), "reply_to": (str, False)},
    "/api/bus/ack": {"id": (str, True)},
    "/api/quarry/propose": {"question_id": (str, True), "title": (str, True), "options": (list, True)},
    "/api/quarry/select": {"question_id": (str, True), "option_id": (str, True), "feed_sha256": (str, True),
                           "question_revision": (int, False), "custom_note": (str, False)},
    "/api/surface": {"type": (str, True), "pane": (str, False), "label": (str, False),
                     "width": (int, False), "auto_width": (int, False)},
}


def strict_json_object(raw: bytes) -> Dict[str, Any]:
    """Parse a JSON object refusing duplicate keys and non-finite numbers."""
    def unique(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise CockpitRefusal("JSON_INVALID", "duplicate key")
        return obj

    def no_constant(token: str) -> Any:
        raise CockpitRefusal("JSON_INVALID", f"non-finite {token}")

    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=no_constant)
    except CockpitRefusal:
        raise
    except (UnicodeDecodeError, ValueError):
        raise CockpitRefusal("JSON_INVALID") from None
    if not isinstance(doc, dict):
        raise CockpitRefusal("JSON_NOT_AN_OBJECT")
    return doc


def validate_body_schema(body: Mapping[str, Any], schema: Mapping[str, Tuple[type, bool]]) -> None:
    for key in body:
        if key not in schema:
            raise CockpitRefusal(f"UNKNOWN_KEY:{key}")
    for key, (kind, required) in schema.items():
        if key not in body:
            if required:
                raise CockpitRefusal(f"MISSING_KEY:{key}")
            continue
        value = body[key]
        if isinstance(value, bool) and kind is not bool:
            raise CockpitRefusal(f"WRONG_TYPE:{key}")
        if not isinstance(value, kind):
            raise CockpitRefusal(f"WRONG_TYPE:{key}")


def security_headers(csp: str) -> Dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": csp,
    }


def inline_script_sha256(html: str) -> str:
    """Return the CSP source token for the single inline script (refuse zero or several)."""
    scripts = re.findall(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", html, flags=re.S | re.I)
    if len(scripts) != 1 or "src=" in scripts[0][0].lower():
        raise CockpitRefusal("ASSET_SCRIPT_CONTRACT_INVALID", f"inline scripts={len(scripts)}", 500)
    digest = hashlib.sha256(scripts[0][1].encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def build_csp(policy: Mapping[str, str], script_hash: str) -> str:
    parts = []
    for directive, value in policy.items():
        if directive == "script-src":
            value = f"{value} {script_hash}"
        parts.append(f"{directive} {value}")
    return "; ".join(parts)


def load_asset_html() -> str:
    return package_files("patchwork_os").joinpath(ASSET_NAME).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Authentication state (bearer token file, single-use bootstrap code, cookie session + CSRF)
# ---------------------------------------------------------------------------

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_private_file(path: Path, text: str) -> None:
    """Create or replace ``path`` with mode 0600 without following a symlink."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class AuthState:
    """Operator credentials: bearer token (file), bootstrap codes, cookie sessions, CSRF."""

    def __init__(self, state_dir: Path, auth_cfg: Mapping[str, Any], *, clock: Callable[[], float] = time.time) -> None:
        self.cfg = auth_cfg
        self.clock = clock
        self.token_path = state_dir / str(auth_cfg["token_filename"])
        bearer = secrets.token_urlsafe(32)
        write_private_file(self.token_path, bearer + "\n")
        self._bearer_digest = _sha(bearer)
        self._secret = secrets.token_bytes(32)
        self._sessions: set[str] = set()
        self._codes: Dict[str, float] = {}
        self._lock = threading.Lock()

    def bearer_ok(self, value: str) -> bool:
        return hmac.compare_digest(_sha(value), self._bearer_digest)

    def mint_bootstrap_code(self) -> str:
        code = secrets.token_urlsafe(24)
        with self._lock:
            self._codes[_sha(code)] = self.clock() + float(self.cfg["bootstrap_ttl_seconds"])
        return code

    def redeem_code(self, code: str) -> Optional[str]:
        with self._lock:
            expiry = self._codes.pop(_sha(code), None)
        if expiry is None or self.clock() > expiry:
            return None
        return self.mint_session()

    def mint_session(self) -> str:
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions.add(_sha(sid))
        return sid

    def session_ok(self, sid: Optional[str]) -> bool:
        return bool(sid) and _sha(sid or "") in self._sessions

    def csrf_for(self, sid: str) -> str:
        return hmac.new(self._secret, sid.encode("utf-8"), hashlib.sha256).hexdigest()


def parse_cookies(header: Optional[str]) -> Dict[str, str]:
    jar: Dict[str, str] = {}
    for part in (header or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name:
            jar[name] = value
    return jar


# ---------------------------------------------------------------------------
# Pull-only hash-chained mailbox
# ---------------------------------------------------------------------------

BODY_FORBIDDEN_RE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
KEY_FORBIDDEN_RE = re.compile("[\x00-\x1f\x7f-\x9f]")


class Mailbox:
    """Pull-only mailbox over a hash-chained ledger; reads never write."""

    def __init__(self, ledger: HashChainLedger, limits: Mapping[str, Any], *,
                 clock: Callable[[], float] = time.time,
                 on_event: Optional[Callable[[str, Dict[str, Any]], None]] = None) -> None:
        self.ledger = ledger
        self.limits = limits
        self.clock = clock
        self.on_event = on_event or (lambda kind, data: None)
        self.operator = str(limits["operator_session"])
        self.page_default, self.page_max = inbox_page_bounds(limits)
        self.sessions: Dict[str, Dict[str, Any]] = {self.operator: {"live": True, "token_sha256": None, "expires_at": None}}
        self.messages: Dict[str, Dict[str, Any]] = {}
        self.order: List[str] = []
        self.acks: Dict[str, Dict[str, Any]] = {}
        self.keys: Dict[Tuple[str, str], str] = {}
        self.frozen: Dict[frozenset, float] = {}
        self.seq = 0
        self._lock = threading.RLock()
        self._rebuild()

    def _rebuild(self) -> None:
        for row in self.ledger.rows():
            kind = row.get("kind")
            if kind in self.limits["kinds"]:
                self._index_message(row)
            elif kind == "ack":
                self.acks[row["id"]] = row
            if isinstance(row.get("seq"), int):
                self.seq = max(self.seq, row["seq"])

    def _index_message(self, row: Dict[str, Any]) -> None:
        self.messages[row["id"]] = row
        self.order.append(row["id"])
        if row.get("key"):
            self.keys[(row["from_id"], row["key"])] = row["id"]

    # -- sessions --------------------------------------------------------
    def register_session(self, session_id: str, *, ttl_seconds: Optional[float] = None) -> str:
        """Register a live session and return its bus token (only the digest is kept)."""
        token = "pwosb1." + secrets.token_urlsafe(32)
        expires = self.clock() + float(ttl_seconds) if ttl_seconds else None
        with self._lock:
            self.sessions[session_id] = {"live": True, "token_sha256": _sha(token), "expires_at": expires}
        self.on_event("session_registered", {"session_id": session_id})
        return token

    def end_session(self, session_id: str) -> None:
        with self._lock:
            if session_id == self.operator or not self.sessions.get(session_id, {}).get("live"):
                return
            self.sessions[session_id] = {**self.sessions[session_id], "live": False, "token_sha256": None}
        self.on_event("session_ended", {"session_id": session_id})

    def session_for_token(self, token: str) -> Optional[str]:
        digest = _sha(token)
        now = self.clock()
        for sid, info in self.sessions.items():
            stored = info.get("token_sha256")
            if stored and hmac.compare_digest(stored, digest):
                if not info["live"] or (info["expires_at"] is not None and now > info["expires_at"]):
                    return None
                return sid
        return None

    def _is_live(self, session_id: str) -> bool:
        info = self.sessions.get(session_id)
        if not info or not info["live"]:
            return False
        return info["expires_at"] is None or self.clock() <= info["expires_at"]

    # -- read side -------------------------------------------------------
    def unread_for(self, session_id: str) -> int:
        return sum(1 for mid in self.order if self.messages[mid]["to_id"] == session_id and mid not in self.acks)

    def inbox(self, session_id: str, *, after: int = 0, limit: Optional[int] = None,
              requester: Optional[str] = None) -> Dict[str, Any]:
        """One inbox page; an omitted ``limit`` uses the configured ``inbox_page_default``."""
        limit = self.page_default if limit is None else limit
        if not (1 <= int(limit) <= self.page_max) or int(after) < 0:
            raise CockpitRefusal("QUERY_INVALID", status=400)
        if requester is not None and requester not in (self.operator, session_id):
            raise CockpitRefusal("FORBIDDEN", status=403)
        with self._lock:
            mine = [self.messages[m] for m in self.order
                    if self.messages[m]["to_id"] == session_id and self.messages[m]["seq"] > after]
            page = mine[: int(limit)]
            projected = [{
                "id": m["id"], "seq": m["seq"], "from_id": m["from_id"], "to_id": m["to_id"], "kind": m["kind"],
                "body": m["body"], "reply_to": m.get("reply_to"), "depth": m["depth"], "utc": m["utc"],
                "sha256": m["sha256"], "acked": m["id"] in self.acks,
            } for m in page]
            return {"messages": projected, "unread": self.unread_for(session_id), "has_more": len(mine) > len(page),
                    "next_after": page[-1]["seq"] if page else after}

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            by_session: Dict[str, Dict[str, Any]] = {}
            for sid in self.sessions:
                to_me = [self.messages[m] for m in self.order if self.messages[m]["to_id"] == sid]
                by_session[sid] = {"live": self._is_live(sid), "unread": self.unread_for(sid),
                                   "last_seq": to_me[-1]["seq"] if to_me else 0}
            recent = [{"seq": self.messages[m]["seq"], "id": m, "from_id": self.messages[m]["from_id"],
                       "to_id": self.messages[m]["to_id"], "kind": self.messages[m]["kind"]} for m in self.order[-10:]]
            return {"bus_seq": self.seq, "total_unread": sum(v["unread"] for v in by_session.values()),
                    "by_session": by_session, "recent_pulses": recent}

    # -- write side ------------------------------------------------------
    def _receipt(self, row: Mapping[str, Any]) -> Dict[str, Any]:
        return {"status": "ok", "id": row["id"], "seq": row["seq"], "from_id": row["from_id"],
                "to_id": row["to_id"], "depth": row["depth"], "utc": row["utc"], "sha256": row["sha256"]}

    def _validate_body(self, body: Any) -> None:
        if not isinstance(body, str) or not (1 <= len(body) <= int(self.limits["max_body_chars"])):
            raise CockpitRefusal("BODY_INVALID", "length", 400)
        try:
            encoded = body.encode("utf-8")
        except UnicodeEncodeError:
            raise CockpitRefusal("BODY_INVALID", "encoding", 400) from None
        if len(encoded) > int(self.limits["max_body_bytes"]):
            raise CockpitRefusal("BODY_INVALID", "bytes", 400)
        if BODY_FORBIDDEN_RE.search(body):
            raise CockpitRefusal("BODY_INVALID", "control character", 400)

    def _pair_alternations(self, a: str, b: str, now: float) -> Tuple[int, Optional[str]]:
        window = float(self.limits["pingpong_window_seconds"])
        sources = [self.messages[m]["from_id"] for m in self.order
                   if {self.messages[m]["from_id"], self.messages[m]["to_id"]} == {a, b}
                   and now - float(self.messages[m]["ts"]) <= window]
        switches = sum(1 for i in range(1, len(sources)) if sources[i] != sources[i - 1])
        return switches, (sources[-1] if sources else None)

    def send(self, sender: str, to: str, kind: str, body: str, *, key: Optional[str] = None,
             reply_to: Optional[str] = None) -> Dict[str, Any]:
        self._validate_body(body)
        if kind not in self.limits["kinds"]:
            raise CockpitRefusal("KIND_INVALID", str(kind), 400)
        if key is not None and (not key or len(key) > int(self.limits["max_key_chars"]) or KEY_FORBIDDEN_RE.search(key)):
            raise CockpitRefusal("KEY_INVALID", status=400)
        with self._lock:
            if not self._is_live(sender):
                raise CockpitRefusal("AUTH_REQUIRED", "sender", 401)
            if key is not None and (sender, key) in self.keys:
                prior = self.messages[self.keys[(sender, key)]]
                if (prior["to_id"], prior["body"], prior["kind"], prior.get("reply_to")) == (to, body, kind, reply_to):
                    return self._receipt(prior)
                raise CockpitRefusal("KEY_CONFLICT", status=409)
            if not self._is_live(to):
                raise CockpitRefusal("NOT_FOUND", "target", 404)
            depth = 0
            if reply_to is not None:
                parent = self.messages.get(reply_to)
                if parent is None or parent["to_id"] != sender or parent["from_id"] != to:
                    raise CockpitRefusal("NOT_FOUND", "reply_to", 404)
                depth = int(parent["depth"]) + 1
                if depth > int(self.limits["max_depth"]):
                    raise CockpitRefusal("LOOP_DEPTH", str(depth), 429)
            now = self.clock()
            pair = frozenset((sender, to))
            if self.frozen.get(pair, 0.0) > now:
                raise CockpitRefusal("THREAD_FROZEN", status=409)
            switches, last_source = self._pair_alternations(sender, to, now)
            if last_source is not None and last_source != sender and switches >= int(self.limits["pingpong_max_alternations"]):
                self.frozen[pair] = now + float(self.limits["pingpong_window_seconds"])
                raise CockpitRefusal("THREAD_FROZEN", status=409)
            sent_last_minute = sum(1 for m in self.order if self.messages[m]["from_id"] == sender
                                   and now - float(self.messages[m]["ts"]) < 60.0)
            if sent_last_minute >= int(self.limits["rate_per_min"]):
                raise CockpitRefusal("RATE_LIMITED", status=429)
            if self.unread_for(to) >= int(self.limits["inbox_max_unread"]):
                raise CockpitRefusal("INBOX_FULL", status=429)
            record = {"kind": kind, "id": uuid.uuid4().hex, "seq": self.seq + 1, "ts": now, "key": key or "",
                      "body": body, "reply_to": reply_to, "depth": depth, "from_id": sender, "to_id": to}
            try:
                row = self.ledger.append(record)
            except LedgerError as exc:
                raise CockpitRefusal("LEDGER_UNAVAILABLE", exc.code, 507) from None
            self.seq = row["seq"]
            self._index_message(row)
            meta = {"v": 1, "seq": row["seq"], "id": row["id"], "ts": now, "sha256": row["sha256"],
                    "total_unread": sum(self.unread_for(s) for s in self.sessions), "unread_to": self.unread_for(to),
                    "from_id": sender, "to_id": to, "kind": kind}
        self.on_event("bus_message", meta)
        return self._receipt(row)

    def ack(self, actor: str, msg_id: str) -> Dict[str, Any]:
        with self._lock:
            msg = self.messages.get(msg_id)
            if msg is None:
                raise CockpitRefusal("NOT_FOUND", "message", 404)
            if actor != self.operator and msg["to_id"] != actor:
                raise CockpitRefusal("FORBIDDEN", status=403)
            prior = self.acks.get(msg_id)
            if prior is not None:
                return {"status": "ok", "acked": True, "id": msg_id, "seq": prior["seq"], "utc": prior["utc"], "sha256": prior["sha256"]}
            try:
                row = self.ledger.append({"kind": "ack", "id": msg_id, "ts": self.clock(), "acked_by": actor, "seq": self.seq + 1})
            except LedgerError as exc:
                raise CockpitRefusal("LEDGER_UNAVAILABLE", exc.code, 507) from None
            self.seq = row["seq"]
            self.acks[msg_id] = row
        self.on_event("bus_ack", {"v": 1, "seq": row["seq"], "id": msg_id, "acked_by": actor})
        return {"status": "ok", "acked": True, "id": msg_id, "seq": row["seq"], "utc": row["utc"], "sha256": row["sha256"]}


# ---------------------------------------------------------------------------
# Live-pane worktree ownership guard
# ---------------------------------------------------------------------------

def _resolve(path: Any) -> Path:
    text = str(path)
    if not text or "\x00" in text:
        raise ValueError("unresolvable path")
    return Path(text).resolve()


def _is_within(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


def decide_worktree_reclaim(request: Mapping[str, Any], observations: Mapping[str, Any],
                            wt_cfg: Mapping[str, Any]) -> Dict[str, Any]:
    """Pure decision table for reclaiming a session worktree (first matching row wins).

    ``request``: ``worktree_root``, ``cwd``, ``workspace``, ``session``.
    ``observations``: ``dest_is_dir`` (bool), ``inventory`` (``"unknown"`` or a list of panes
    with ``session_name`` and ``cwd``), ``marker`` (dict, ``None`` or ``"unparsable"``) and
    ``git`` (``{"ok", "status", "stash", "head"}`` or ``None``).
    Returns ``{}`` when the guard does not apply, else ``worktree_status`` which is one of
    ``not_found``, ``check_failed``, ``live_pane_refused``, ``unowned_skipped``,
    ``preserved_dirty`` or ``prune_eligible`` (the executor turns the last one into
    ``pruned_clean`` or ``prune_failed``).
    """
    root, cwd, session = request.get("worktree_root"), request.get("cwd"), request.get("session")
    workspace = request.get("workspace")
    if not root or not cwd or workspace not in (None, *wt_cfg["workspace_values"]):
        return {}
    try:
        root_p, dest = _resolve(root), _resolve(cwd)
    except (OSError, ValueError, RuntimeError):
        return {}
    if dest.parent != root_p or dest.name != session or not re.fullmatch(wt_cfg["session_name_pattern"], str(session)):
        return {}

    def verdict(status: str, **extra: Any) -> Dict[str, Any]:
        return {"worktree_reclaimed": False, "worktree_status": status, "path": dest.as_posix(), **extra}

    if not observations.get("dest_is_dir"):
        return verdict("not_found")
    inventory = observations.get("inventory")
    if inventory == "unknown" or not isinstance(inventory, list):
        return verdict("check_failed", reason="pane_inventory_unknown")
    for pane in inventory:
        if pane.get("session_name") == session:
            return verdict("live_pane_refused", pane=pane.get("pane_id"))
        try:
            pane_cwd = _resolve(pane.get("cwd") or "")
        except (OSError, ValueError, RuntimeError):
            return verdict("check_failed", reason="pane_cwd_unresolvable", pane=pane.get("pane_id"))
        if _is_within(pane_cwd, dest):
            return verdict("live_pane_refused", pane=pane.get("pane_id"))
    marker = observations.get("marker")
    if not isinstance(marker, dict) or marker.get("owner") != wt_cfg["owner"] or marker.get("session") != session:
        return verdict("unowned_skipped")
    git = observations.get("git")
    if not isinstance(git, dict) or not git.get("ok"):
        return verdict("check_failed", reason="git_probe_failed")
    base_head = marker.get("base_head")
    if git.get("status", "").strip() or git.get("stash", "").strip() or (base_head and git.get("head") != base_head):
        return verdict("preserved_dirty")
    return verdict("prune_eligible")


def marker_path(dest: Path, relpath: str) -> Path:
    """Locate the owner marker, following a linked worktree's ``.git`` pointer file."""
    parts = Path(relpath).parts
    git_entry = dest / ".git"
    if parts and parts[0] == ".git" and git_entry.is_file():
        text = git_entry.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir:"):
            gitdir = Path(text.split(":", 1)[1].strip())
            gitdir = gitdir if gitdir.is_absolute() else (dest / gitdir)
            return gitdir.joinpath(*parts[1:])
    return dest / relpath


def write_worktree_marker(dest: Path, session: str, wt_cfg: Mapping[str, Any], base_head: str) -> Path:
    target = marker_path(dest, wt_cfg["marker_relpath"])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"owner": wt_cfg["owner"], "session": session, "base_head": base_head},
                                 sort_keys=True) + "\n", encoding="utf-8")
    return target


def run_git_probe(dest: Path, wt_cfg: Mapping[str, Any]) -> Dict[str, Any]:
    """Run the three read-only git probes with ``shell=False``; any failure is ``ok: False``."""
    git = str(wt_cfg["git_executable"])
    timeout = float(wt_cfg["git_timeout_seconds"])
    out: Dict[str, Any] = {"ok": True}
    for name, argv in (("status", ["status", "--porcelain", "--untracked-files=all"]),
                       ("head", ["rev-parse", "HEAD"]), ("stash", ["stash", "list"])):
        try:
            proc = subprocess.run([git, "-C", str(dest), *argv], capture_output=True, shell=False,
                                  timeout=timeout, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return {"ok": False, "failed": name}
        if proc.returncode != 0:
            return {"ok": False, "failed": name}
        out[name] = proc.stdout.decode("utf-8", errors="replace").strip()
    return out


def _read_marker(dest: Path, wt_cfg: Mapping[str, Any]) -> Any:
    try:
        path = marker_path(dest, wt_cfg["marker_relpath"])
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else "unparsable"
    except (OSError, ValueError):
        return "unparsable"


def _rmtree_readonly_safe(path: Path) -> None:
    def _clear_ro_and_retry(func: Any, target: str, _exc: Any) -> None:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        func(target)

    try:
        shutil.rmtree(path, onexc=_clear_ro_and_retry)
    except TypeError:
        shutil.rmtree(path, onerror=_clear_ro_and_retry)


def reclaim_worktree(request: Mapping[str, Any], wt_cfg: Mapping[str, Any], *,
                     inventory_provider: Callable[[], Any],
                     git_probe: Optional[Callable[[Path], Dict[str, Any]]] = None,
                     remover: Callable[[Path], None] = _rmtree_readonly_safe) -> Dict[str, Any]:
    """Executor: observe, decide, re-check the pane inventory right before removal, then prune."""
    probe = git_probe or (lambda d: run_git_probe(d, wt_cfg))

    def observe(dest: Optional[Path]) -> Dict[str, Any]:
        is_dir = bool(dest and dest.is_dir())
        return {"dest_is_dir": is_dir, "inventory": inventory_provider(),
                "marker": _read_marker(dest, wt_cfg) if is_dir and dest else None,
                "git": probe(dest) if is_dir and dest else None}

    try:
        dest = _resolve(request.get("cwd") or "")
    except (OSError, ValueError, RuntimeError):
        dest = None
    first = decide_worktree_reclaim(request, observe(dest), wt_cfg)
    if first.get("worktree_status") != "prune_eligible" or dest is None:
        return first
    second = decide_worktree_reclaim(request, {**observe(dest)}, wt_cfg)
    if second.get("worktree_status") != "prune_eligible":
        return second
    try:
        remover(dest)
    except OSError as exc:
        return {**second, "worktree_status": "prune_failed", "error": type(exc).__name__}
    if dest.exists():
        return {**second, "worktree_status": "prune_failed", "error": "still_present"}
    return {**second, "worktree_reclaimed": True, "worktree_status": "pruned_clean"}


# ---------------------------------------------------------------------------
# Server-sent events
# ---------------------------------------------------------------------------

SSE_HEARTBEAT = b": ping\n\n"
CURSOR_RE = re.compile(r"^[0-9]{1,20}$")


def sse_frame(data: Any, *, event: Optional[str] = None, event_id: Optional[int] = None) -> bytes:
    payload = data if isinstance(data, str) else json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    lines: List[str] = []
    if event_id is not None:
        lines.append(f"id: {int(event_id)}")
    if event:
        if "\n" in event or "\r" in event:
            raise CockpitRefusal("SSE_EVENT_INVALID")
        lines.append(f"event: {event}")
    lines.extend(f"data: {part}" for part in payload.replace("\r", "").split("\n"))
    return ("\n".join(lines) + "\n\n").encode("utf-8")


def parse_resume_cursor(after: Optional[str], last_event_id: Optional[str]) -> int:
    values: List[int] = []
    for raw in (after, last_event_id):
        if raw is None or raw == "":
            continue
        if not CURSOR_RE.fullmatch(raw):
            raise CockpitRefusal("CURSOR_INVALID", status=400)
        values.append(int(raw))
    return max(values) if values else 0


class EventBands:
    """One subscriber queue: latest-only ``state`` band plus a capped FIFO typed band."""

    def __init__(self, typed_cap: int) -> None:
        self.typed_cap = int(typed_cap)
        self._cond = threading.Condition()
        self._state: Optional[Dict[str, Any]] = None
        self._typed: Deque[Tuple[str, Dict[str, Any]]] = deque()
        self.dropped = 0

    def put_state(self, state: Dict[str, Any]) -> None:
        with self._cond:
            self._state = state
            self._cond.notify_all()

    def put_typed(self, event: str, data: Dict[str, Any]) -> None:
        with self._cond:
            self._typed.append((event, data))
            while len(self._typed) > self.typed_cap:
                self._typed.popleft()
                self.dropped += 1
            self._cond.notify_all()

    def drain(self, timeout: float = 0.0) -> List[Tuple[str, Dict[str, Any]]]:
        with self._cond:
            if self._state is None and not self._typed and timeout > 0:
                self._cond.wait(timeout)
            out: List[Tuple[str, Dict[str, Any]]] = []
            if self._state is not None:
                out.append(("state", self._state))
                self._state = None
            out.extend(self._typed)
            self._typed.clear()
            return out


class EventHub:
    """Fan-out to subscribers; a new state is published only when its digest (minus ``ts``) changes."""

    def __init__(self, typed_cap: int) -> None:
        self.typed_cap = typed_cap
        self._subs: List[EventBands] = []
        self._lock = threading.Lock()
        self._last_digest: Optional[str] = None
        self._last_state: Optional[Dict[str, Any]] = None

    def subscribe(self) -> EventBands:
        bands = EventBands(self.typed_cap)
        with self._lock:
            self._subs.append(bands)
            if self._last_state is not None:
                bands.put_state(self._last_state)
        return bands

    def unsubscribe(self, bands: EventBands) -> None:
        with self._lock:
            if bands in self._subs:
                self._subs.remove(bands)

    def publish_state(self, state: Dict[str, Any]) -> bool:
        digest = hashlib.sha256(canonical_bytes({k: v for k, v in state.items() if k != "ts"})).hexdigest()
        with self._lock:
            if digest == self._last_digest:
                return False
            self._last_digest, self._last_state = digest, state
            subs = list(self._subs)
        for bands in subs:
            bands.put_state(state)
        return True

    def publish_typed(self, event: str, data: Dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subs)
        for bands in subs:
            bands.put_typed(event, data)


# ---------------------------------------------------------------------------
# Cross-OS keybinding contract
# ---------------------------------------------------------------------------

MODIFIER_ORDER = ("Ctrl", "Alt", "Shift", "Meta")
_MODIFIER_ALIASES = {"ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "option": "Alt", "shift": "Shift",
                     "meta": "Meta", "cmd": "Meta", "command": "Meta", "super": "Meta", "win": "Meta"}
_MODIFIER_KEYS = {"control", "alt", "shift", "meta", "altgraph", "os"}


def normalize_chord(*, code: str = "", key: str = "", ctrl: bool = False, alt: bool = False,
                    shift: bool = False, meta: bool = False) -> str:
    """Normalize a keydown to ``Ctrl+Alt+Shift+Meta+KEY`` using the physical ``KeyX`` code first."""
    match = re.fullmatch(r"Key([A-Z])", code or "")
    base = match.group(1) if match else (key or "").upper()
    if base.lower() in _MODIFIER_KEYS:
        base = ""
    mods = [name for name, flag in zip(MODIFIER_ORDER, (ctrl, alt, shift, meta)) if flag]
    return "+".join(mods + ([base] if base else []))


def canonical_binding(text: str) -> str:
    tokens = [t.strip() for t in str(text).split("+") if t.strip()]
    if not tokens:
        raise CockpitRefusal("KEYBINDINGS_INVALID", "empty chord")
    mods: set[str] = set()
    base = ""
    for token in tokens:
        alias = _MODIFIER_ALIASES.get(token.lower())
        if alias:
            mods.add(alias)
        elif base:
            raise CockpitRefusal("KEYBINDINGS_INVALID", f"two keys in {text!r}")
        else:
            base = token.upper()
    if not base:
        raise CockpitRefusal("KEYBINDINGS_INVALID", f"no key in {text!r}")
    return "+".join([m for m in MODIFIER_ORDER if m in mods] + [base])


def validate_keybindings(bindings: Mapping[str, Any]) -> Dict[str, str]:
    """Return ``{action: canonical chord}``; values must be non-empty strings and unique."""
    if not isinstance(bindings, Mapping) or not bindings:
        raise CockpitRefusal("KEYBINDINGS_INVALID", "mapping required")
    out: Dict[str, str] = {}
    for action, chord in bindings.items():
        if not isinstance(chord, str) or not chord.strip():
            raise CockpitRefusal("KEYBINDINGS_INVALID", f"{action} empty")
        out[str(action)] = canonical_binding(chord)
    if len(set(out.values())) != len(out):
        raise CockpitRefusal("KEYBINDINGS_INVALID", "duplicate chord")
    return out


def handle_key_event(event: Mapping[str, Any], bindings: Mapping[str, str]) -> Dict[str, Any]:
    """Mirror of the page handler: bound chords are swallowed and act once (never on repeat)."""
    if event.get("type") != "keydown" or event.get("isComposing"):
        return {"pass_through": True, "action": None, "act": False}
    chord = normalize_chord(code=str(event.get("code", "")), key=str(event.get("key", "")),
                            ctrl=bool(event.get("ctrlKey")), alt=bool(event.get("altKey")),
                            shift=bool(event.get("shiftKey")), meta=bool(event.get("metaKey")))
    canonical = validate_keybindings(bindings) if bindings else {}
    action = next((a for a, c in canonical.items() if c == chord), None)
    if action is None:
        return {"pass_through": True, "action": None, "act": False, "chord": chord}
    return {"pass_through": False, "action": action, "act": not event.get("repeat"), "chord": chord,
            "prevent_default": True}


def platform_keymap(bindings: Mapping[str, str], keymap_cfg: Mapping[str, Any], platform: str) -> Dict[str, Any]:
    """Derived per-OS table: the same chord set everywhere, rendered with native modifier names."""
    labels = keymap_cfg["platform_labels"].get(platform)
    if labels is None:
        raise CockpitRefusal("PLATFORM_UNKNOWN", platform)
    canonical = validate_keybindings(bindings)
    rows = []
    for action, chord in canonical.items():
        physical = "+".join(labels.get(part, part) for part in chord.split("+"))
        rows.append({"action": action, "chord": chord, "physical": physical})
    native = canonical_binding(keymap_cfg["native_paste"][platform])
    return {"platform": platform, "bindings": rows,
            "native_paste": "+".join(labels.get(p, p) for p in native.split("+")),
            "interrupt_passthrough": "+".join(labels.get(p, p) for p in ("Ctrl", "C"))}


def sanitize_paste(text: str, *, bracketed: bool) -> str:
    clean = text.replace("\x1b", "").replace("\x9b", "")
    return f"\x1b[200~{clean}\x1b[201~" if bracketed else clean


def split_key_batches(text: str, max_bytes: int) -> List[str]:
    """Split into batches of at most ``max_bytes`` UTF-8 bytes; a CR always travels alone."""
    if max_bytes < 4:
        raise CockpitRefusal("MAX_KEY_BYTES_INVALID")
    batches: List[str] = []
    current, size = "", 0
    for ch in text:
        if ch == "\r":
            if current:
                batches.append(current)
            batches.append("\r")
            current, size = "", 0
            continue
        width = len(ch.encode("utf-8"))
        if size + width > max_bytes:
            batches.append(current)
            current, size = "", 0
        current += ch
        size += width
    if current:
        batches.append(current)
    return batches


# ---------------------------------------------------------------------------
# Surface SSoT registry
# ---------------------------------------------------------------------------

SURFACE_HOME: Dict[str, Any] = {"kind": "home", "pane": None, "label": "", "auto_width": 0}


def reduce_surface(state: Mapping[str, Any], action: Mapping[str, Any]) -> Dict[str, Any]:
    """Pure reducer deciding the single visible surface."""
    current = dict(state)
    kind = action.get("type")
    pane = action.get("pane")
    if kind == "open-live":
        if not pane:
            return dict(SURFACE_HOME)
        width = current["auto_width"] if current["kind"] == "live" and current["pane"] == pane else 0
        return {"kind": "live", "pane": pane, "label": action.get("label") or "", "auto_width": width}
    if kind == "mark-ended":
        if current["kind"] == "live" and current["pane"] == pane:
            return {**current, "kind": "ended", "label": action.get("label") or current["label"]}
        return current
    if kind == "open-replay":
        return {"kind": "replay", "pane": None, "label": action.get("label") or "",
                "auto_width": int(action.get("auto_width") or 0)}
    if kind == "set-width":
        width = action.get("width")
        if current["kind"] == "home" or not isinstance(width, int) or isinstance(width, bool):
            return current
        if current["kind"] in ("live", "ended") and pane is not None and pane != current["pane"]:
            return current
        if width == current["auto_width"]:
            return current
        return {**current, "auto_width": width}
    if kind == "close":
        return dict(SURFACE_HOME)
    return current


class SurfaceRegistry:
    def __init__(self, on_change: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        self.state: Dict[str, Any] = dict(SURFACE_HOME)
        self.on_change = on_change or (lambda s: None)
        self._lock = threading.Lock()

    def dispatch(self, action: Mapping[str, Any]) -> Tuple[Dict[str, Any], bool]:
        with self._lock:
            new = reduce_surface(self.state, action)
            changed = new != self.state
            if changed:
                self.state = new
        if changed:
            self.on_change(dict(new))
        return dict(new), changed


# ---------------------------------------------------------------------------
# Quarry 5-axis ROI radar decision surface
# ---------------------------------------------------------------------------

def _decimal(value: Any, what: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise CockpitRefusal("QUARRY_SELECTOR_CONTRACT_VIOLATION", f"{what} not numeric")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise CockpitRefusal("QUARRY_SELECTOR_CONTRACT_VIOLATION", f"{what} not numeric") from None
    if not number.is_finite():
        raise CockpitRefusal("QUARRY_SELECTOR_CONTRACT_VIOLATION", f"{what} not finite")
    return number


def compute_option_score(facets: Sequence[Mapping[str, Any]]) -> Decimal:
    return sum((_decimal(f["value"], "value") * _decimal(f["weight"], "weight") for f in facets), Decimal(0))


def validate_option(option: Mapping[str, Any], contract: Mapping[str, Any]) -> None:
    facets = option.get("facets")
    if facets and not option.get("computed"):
        raise CockpitRefusal("OPTION_COMPUTED_REQUIRED", str(option.get("option_id")))
    axes = contract["axes"]
    fail = "QUARRY_SELECTOR_CONTRACT_VIOLATION"
    if not isinstance(facets, list) or len(facets) != len(axes):
        raise CockpitRefusal(fail, "facet count")
    for facet, axis in zip(facets, axes):
        if facet.get("facet") != axis["id"]:
            raise CockpitRefusal(fail, f"facet order {facet.get('facet')} != {axis['id']}")
        value = _decimal(facet.get("value"), "value")
        if not (Decimal(0) <= value <= Decimal(100)):
            raise CockpitRefusal(fail, f"value out of range {value}")
        if _decimal(facet.get("weight"), "weight") != _decimal(axis["weight_pct"], "weight_pct") / Decimal(100):
            raise CockpitRefusal(fail, f"weight mismatch {axis['id']}")
        if facet.get("basis") not in contract["allowed_bases"]:
            raise CockpitRefusal(fail, f"basis {facet.get('basis')}")
        if contract.get("require_reason") and not str(facet.get("reason", "")).strip():
            raise CockpitRefusal(fail, f"reason required {axis['id']}")
    claimed = _decimal(option["computed"].get("score"), "score")
    if abs(claimed - compute_option_score(facets)) > _decimal(contract["score_tolerance"], "score_tolerance"):
        raise CockpitRefusal(fail, f"computed score {claimed} != {compute_option_score(facets)}")


def validate_proposal(proposal: Mapping[str, Any], contract: Mapping[str, Any]) -> None:
    options = proposal.get("options")
    if not isinstance(options, list) or len(options) < int(contract["min_options"]):
        raise CockpitRefusal("QUARRY_SELECTOR_CONTRACT_VIOLATION", "too few options")
    ids = [o.get("option_id") for o in options]
    if len(set(ids)) != len(ids) or not all(isinstance(i, str) and i for i in ids):
        raise CockpitRefusal("QUARRY_SELECTOR_CONTRACT_VIOLATION", "option ids must be unique")
    for option in options:
        validate_option(option, contract)


def radar_points(values: Sequence[float], *, cx: float, cy: float, max_r: float) -> List[Tuple[float, float]]:
    """Axis ``i`` sits at angle ``-pi/2 + 2*pi*i/n``; radius scales with ``clamp(v, 0, 100)``."""
    n = len(values)
    if n < 3:
        raise CockpitRefusal("RADAR_AXES_INSUFFICIENT", str(n))
    pts = []
    for i, value in enumerate(values):
        angle = -math.pi / 2 + 2 * math.pi * i / n
        radius = max_r * max(0.0, min(100.0, float(value))) / 100.0
        pts.append((round(cx + radius * math.cos(angle), 3), round(cy + radius * math.sin(angle), 3)))
    return pts


def proposal_sha256(proposal: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(dict(proposal))).hexdigest()


class QuarryBoard:
    """Questions with option sets; a choice is recorded only by an explicit ``select``."""

    def __init__(self, choices: HashChainLedger, decisions: HashChainLedger, contract: Mapping[str, Any], *,
                 on_event: Optional[Callable[[str, Dict[str, Any]], None]] = None) -> None:
        self.choices = choices
        self.decisions = decisions
        self.contract = contract
        self.on_event = on_event or (lambda k, d: None)
        self.questions: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._rebuild()

    def _rebuild(self) -> None:
        for row in self.choices.rows():
            if row.get("kind") == "quarry_proposed":
                self.questions[row["question_id"]] = {"proposal": row["proposal"], "revision": row["revision"],
                                                      "feed_sha256": row["feed_sha256"], "choice": None}
            elif row.get("kind") == "quarry_choice" and row["question_id"] in self.questions:
                self.questions[row["question_id"]]["choice"] = row
        for idx, row in enumerate(self.decisions.rows(), start=1):
            if row.get("seq") != idx:
                raise CockpitRefusal("DECISION_SEQUENCE_INVALID", str(idx), 500)

    def public(self) -> Dict[str, Any]:
        with self._lock:
            return {qid: {"proposal": q["proposal"], "revision": q["revision"], "feed_sha256": q["feed_sha256"],
                          "resolved": q["choice"] is not None,
                          "choice": None if q["choice"] is None else q["choice"]["option_id"]}
                    for qid, q in sorted(self.questions.items())}

    def propose(self, proposal: Mapping[str, Any], actor: str) -> Dict[str, Any]:
        validate_proposal(proposal, self.contract)
        feed = proposal_sha256(proposal)
        qid = str(proposal["question_id"])
        with self._lock:
            prior = self.questions.get(qid)
            if prior and prior["feed_sha256"] == feed and prior["choice"] is None:
                return {"status": "ok", "question_id": qid, "revision": prior["revision"], "feed_sha256": feed, "idempotent": True}
            revision = (prior["revision"] + 1) if prior else 1
            row = self.choices.append({"kind": "quarry_proposed", "question_id": qid, "revision": revision,
                                       "feed_sha256": feed, "actor": actor, "proposal": dict(proposal)})
            self.questions[qid] = {"proposal": dict(proposal), "revision": revision, "feed_sha256": feed, "choice": None}
        self.on_event("quarry_proposed", {"question_id": qid, "revision": revision, "feed_sha256": feed, "sha256": row["sha256"]})
        return {"status": "ok", "question_id": qid, "revision": revision, "feed_sha256": feed}

    def select(self, question_id: str, option_id: str, feed_sha256: str, actor: str, *,
               question_revision: Optional[int] = None, custom_note: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            if not self.questions:
                raise CockpitRefusal("QUARRY_ABSENT", status=409)
            question = self.questions.get(question_id)
            if question is None:
                raise CockpitRefusal("QUESTION_UNKNOWN", status=409)
            if question_revision is not None and question_revision != question["revision"]:
                raise CockpitRefusal("REVISION_STALE", status=409)
            if feed_sha256 != question["feed_sha256"]:
                raise CockpitRefusal("FEED_CHANGED", status=409)
            if question["choice"] is not None:
                prior = question["choice"]
                if prior["option_id"] == option_id and prior.get("custom_note") == custom_note:
                    return {"status": "ok", "idempotent": True, "choice_sha256": prior["sha256"]}
                raise CockpitRefusal("ALREADY_RESOLVED", status=409)
            option = next((o for o in question["proposal"]["options"] if o["option_id"] == option_id), None)
            if option is None:
                raise CockpitRefusal("OPTION_UNKNOWN", status=409)
            if option.get("requires_note") and not (custom_note or "").strip():
                raise CockpitRefusal("CUSTOM_NOTE_REQUIRED", status=400)
            if custom_note is not None and len(custom_note) > int(self.contract["custom_note_max_chars"]):
                raise CockpitRefusal("CUSTOM_NOTE_TOO_LONG", status=400)
            record: Dict[str, Any] = {"kind": "quarry_choice", "question_id": question_id, "option_id": option_id,
                                      "feed_sha256": feed_sha256, "actor": actor,
                                      "question_revision": question["revision"]}
            if custom_note is not None:
                record["custom_note"] = custom_note
            choice = self.choices.append(record)
            decision = self.decisions.append(lambda rows: {
                **{k: v for k, v in record.items() if k != "kind"}, "kind": "quarry_choice",
                "seq": len(rows) + 1, "decision_id": uuid.uuid4().hex, "record_sha256": choice["sha256"]})
            question["choice"] = choice
        self.on_event("quarry_resolved", {"question_id": question_id, "option_id": option_id,
                                          "seq": decision["seq"], "sha256": decision["sha256"]})
        return {"status": "ok", "choice_sha256": choice["sha256"], "decision_seq": decision["seq"],
                "decision_sha256": decision["sha256"]}


# ---------------------------------------------------------------------------
# Hybrid DOM + VLA verification
# ---------------------------------------------------------------------------

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def validate_png(raw: bytes) -> Dict[str, Any]:
    """Structural PNG check: magic, per-chunk CRC32, IHDR size, inflatable IDAT, final IEND."""
    if not raw.startswith(PNG_MAGIC):
        return {"ok": False, "code": "PNG_MAGIC_INVALID"}
    offset, idat, width, height, seen_iend, first = 8, b"", 0, 0, False, True
    while offset < len(raw):
        if seen_iend:
            return {"ok": False, "code": "PNG_TRAILING_BYTES"}
        if offset + 12 > len(raw):
            return {"ok": False, "code": "PNG_TRUNCATED"}
        (length,) = struct.unpack(">I", raw[offset:offset + 4])
        ctype = raw[offset + 4:offset + 8]
        data = raw[offset + 8:offset + 8 + length]
        if len(data) != length or offset + 12 + length > len(raw):
            return {"ok": False, "code": "PNG_TRUNCATED"}
        (crc,) = struct.unpack(">I", raw[offset + 8 + length:offset + 12 + length])
        if zlib.crc32(ctype + data) & 0xFFFFFFFF != crc:
            return {"ok": False, "code": "PNG_CRC_MISMATCH", "chunk": ctype.decode("latin-1")}
        if first:
            if ctype != b"IHDR" or length != 13:
                return {"ok": False, "code": "PNG_IHDR_INVALID"}
            width, height = struct.unpack(">II", data[:8])
            if width == 0 or height == 0:
                return {"ok": False, "code": "PNG_IHDR_INVALID"}
            first = False
        if ctype == b"IDAT":
            idat += data
        if ctype == b"IEND":
            seen_iend = True
        offset += 12 + length
    if not seen_iend:
        return {"ok": False, "code": "PNG_IEND_MISSING"}
    try:
        zlib.decompress(idat)
    except zlib.error:
        return {"ok": False, "code": "PNG_IDAT_INVALID"}
    return {"ok": True, "code": None, "width": width, "height": height}


def _strip_sha(value: Any) -> str:
    return str(value or "").removeprefix("sha256:")


def classify_hybrid_verification(*, dom_pass: bool, png_bytes: Optional[bytes] = None,
                                 readback_json: Optional[str] = None, min_anchors: int = 2) -> Dict[str, Any]:
    """DOM PASS is never visual PASS; visual PASS needs a valid PNG plus a bound pixel readback."""
    result: Dict[str, Any] = {"dom": "pass" if dom_pass else "fail", "visual": "not_run", "reasons": []}
    if png_bytes is None or readback_json is None:
        result["reasons"].append("PIXEL_READBACK_ABSENT")
        return result
    png = validate_png(png_bytes)
    if not png["ok"]:
        result["visual"] = "fail"
        result["reasons"].append(png["code"])
        return result
    try:
        readback = strict_json_object(readback_json.encode("utf-8"))
    except CockpitRefusal as exc:
        result["visual"] = "fail"
        result["reasons"].append("READBACK_" + exc.code)
        return result
    digest = hashlib.sha256(png_bytes).hexdigest()
    bound = _strip_sha(readback.get("post_png_sha256") or readback.get("image_sha256"))
    anchors = {str(a).strip() for a in readback.get("anchors", []) if str(a).strip()}
    if readback.get("verified") is not True:
        result["reasons"].append("READBACK_NOT_VERIFIED")
    if bound != digest:
        result["reasons"].append("READBACK_SHA_MISMATCH")
    if len(anchors) < int(min_anchors):
        result["reasons"].append("READBACK_ANCHORS_INSUFFICIENT")
    result["visual"] = "pass" if not result["reasons"] else "fail"
    result["png_sha256"] = "sha256:" + digest
    return result


# ---------------------------------------------------------------------------
# Runtime + HTTP server
# ---------------------------------------------------------------------------

def _cockpit_revision() -> str:
    """Fingerprint the installed cockpit code and asset without a repository or subprocess."""
    package = package_files("patchwork_os")
    parts = [entry.name for entry in package.iterdir() if entry.name.endswith(".py") and entry.is_file()]
    parts.append(ASSET_NAME)
    manifest = {name: hashlib.sha256(package.joinpath(name).read_bytes()).hexdigest() for name in parts}
    return hashlib.sha256(canonical_bytes(manifest)).hexdigest()


def _check_revision(value: Any) -> None:
    if not isinstance(value, str) or not HEX_REV_RE.fullmatch(value):
        raise CockpitRefusal("DEPLOY_REVISION_INVALID")


def stamp_deploy_version(state_dir: Path, revision: Optional[str] = None) -> Dict[str, Any]:
    """Explicit deployment step. Atomically publish the installed revision and check readback."""
    revision = _cockpit_revision() if revision is None else revision
    _check_revision(revision)
    path = assert_path_confined_no_symlink(state_dir, DEPLOY_STAMP)
    atomic_write_bytes(path, canonical_bytes({"schema_version": 1, "revision": revision}) + b"\n")
    return verify_deploy_stamp(state_dir, revision)


def verify_deploy_stamp(state_dir: Path, running_revision: str) -> Dict[str, Any]:
    """Compare the deployment with an independent startup revision, without repairing state."""
    _check_revision(running_revision)
    deployed = None
    try:
        path = assert_path_confined_no_symlink(state_dir, DEPLOY_STAMP)
        stamp = strict_json_object(path.read_bytes())
        validate_body_schema(stamp, {"schema_version": (int, True), "revision": (str, True)})
        if stamp["schema_version"] != 1:
            raise CockpitRefusal("DEPLOY_SCHEMA_INVALID")
        _check_revision(stamp["revision"])
        deployed = stamp["revision"]
        status = "ok" if deployed == running_revision else "mismatch"
    except FileNotFoundError:
        status = "missing"
    except (CockpitRefusal, SafetyError, RecursionError):
        status = "invalid"
    except OSError:
        status = "unreadable"
    return {"deploy_stamp_ok": status == "ok", "stamp_status": status,
            "restart_required": status == "mismatch", "running_revision": running_revision,
            "deployed_revision": deployed}


class CockpitRuntime:
    """Wires the subsystems to one state directory; the HTTP layer is a thin adapter."""

    def __init__(self, cfg: Mapping[str, Any], state_dir: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.cfg = cfg
        self.running_revision = cfg.get("running_revision") or _cockpit_revision()
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        for name in ("bus.jsonl", "choices.jsonl", "decisions.jsonl"):
            check = HashChainLedger(self.state_dir / name).verify()
            if not check["ok"] and not check["torn_tail"]:
                raise CockpitRefusal("LEDGER_CORRUPT", f"{name}: {check['error']}", 500)
        self.hub = EventHub(int(cfg["server"]["sse_typed_queue_cap"]))
        self.bus = Mailbox(HashChainLedger(self.state_dir / "bus.jsonl"), cfg["bus"], clock=clock,
                           on_event=self._typed)
        self.quarry = QuarryBoard(HashChainLedger(self.state_dir / "choices.jsonl"),
                                  HashChainLedger(self.state_dir / "decisions.jsonl"), cfg["quarry"],
                                  on_event=self._typed)
        self.surface = SurfaceRegistry(on_change=lambda s: self.publish_state())
        self.auth = AuthState(self.state_dir, cfg["auth"], clock=clock)
        self.bindings = validate_keybindings(cfg["keybindings"])
        self.stopping = threading.Event()
        self.html = load_asset_html()
        self.csp = build_csp(cfg["csp_policy"], inline_script_sha256(self.html))
        self.publish_state()

    def _typed(self, event: str, data: Dict[str, Any]) -> None:
        self.hub.publish_typed(event, data)
        self.publish_state()

    def snapshot(self) -> Dict[str, Any]:
        bus = self.bus.summary()
        live = sum(info["live"] for sid, info in bus["by_session"].items() if sid != self.bus.operator)
        return {"authority": self.cfg["authority"], "surface": dict(self.surface.state),
                **verify_deploy_stamp(self.state_dir, self.running_revision),
                "launch_capacity": launch_capacity(max_sessions=self.cfg["launch_capacity"]["max_sessions"],
                                                   live_sessions=live),
                "quarry": {"axes": self.cfg["quarry"]["axes"], "radar": self.cfg["quarry"]["radar"],
                           "questions": self.quarry.public()},
                "bus": bus, "keybindings": self.bindings, "ts": time.time()}

    def publish_state(self) -> None:
        self.hub.publish_state(self.snapshot())

    def render_index(self, csrf: str) -> bytes:
        return self.html.replace('content="__PWOS_CSRF__"', f'content="{csrf}"').encode("utf-8")


ROUTES_POST = set(BODY_SCHEMAS)
BUS_ROUTES = {"/api/bus/send", "/api/bus/ack", "/api/bus/inbox"}


def make_handler(runtime: CockpitRuntime) -> type:
    cfg = runtime.cfg
    drain_limits = post_drain_limits(cfg["server"].get("post_drain"))
    allowed_hosts = cfg["allowed_hosts"]
    auth_cfg = cfg["auth"]

    class Handler(BaseHTTPRequestHandler):
        server_version = "pwos-cockpit-v2"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
            return

        @property
        def port(self) -> int:
            return int(self.server.server_address[1])

        def _send(self, status: int, body: bytes, content_type: str, extra: Optional[Dict[str, str]] = None) -> None:
            self.send_response(status)
            headers = {**security_headers(runtime.csp), "Content-Type": content_type,
                       "Content-Length": str(len(body)), **(extra or {})}
            for name, value in headers.items():
                if name == "Set-Cookie":
                    for cookie in value.split("\n"):
                        self.send_header("Set-Cookie", cookie)
                else:
                    self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, doc: Any) -> None:
            self._send(status, json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _refuse(self, exc: CockpitRefusal) -> None:
            self.close_connection = True
            self._json(exc.status, {"error": exc.code, "detail": exc.detail})

        # -- principals --------------------------------------------------
        def _principal(self, path: str) -> Optional[Tuple[str, str, Optional[str]]]:
            bus_token = single_header(self.headers, auth_cfg["bus_token_header"])
            if bus_token is not None:
                if path not in BUS_ROUTES:
                    raise CockpitRefusal("AUTH_REQUIRED", "bus credential outside bus routes", 401)
                guard_fetch_site(self.headers, require_present=True)
                session = runtime.bus.session_for_token(bus_token)
                if session is None:
                    raise CockpitRefusal("AUTH_REQUIRED", "bus credential", 401)
                return ("bus", session, None)
            authz = single_header(self.headers, "Authorization")
            if authz is not None:
                scheme, _, value = authz.partition(" ")
                if scheme != "Bearer" or value.startswith("pwosb1.") or not runtime.auth.bearer_ok(value.strip()):
                    raise CockpitRefusal("AUTH_REQUIRED", "bearer", 401)
                return ("bearer", runtime.bus.operator, None)
            sid = parse_cookies(single_header(self.headers, "Cookie")).get(auth_cfg["session_cookie"])
            if runtime.auth.session_ok(sid):
                return ("cookie", runtime.bus.operator, sid)
            return None

        def _require_principal(self, path: str) -> Tuple[str, str, Optional[str]]:
            principal = self._principal(path)
            if principal is None:
                raise CockpitRefusal("AUTH_REQUIRED", status=401)
            return principal

        # -- GET ---------------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802 - stdlib signature
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query, keep_blank_values=True)
            try:
                guard_host(self.headers, self.port, allowed_hosts)
                if path == "/api/health":
                    self._json(200, {"status": "ok", "authority": cfg["authority"]})
                    return
                if path == "/auth":
                    self._auth_redirect(query)
                    return
                if path in ("/", "/index.html"):
                    self._index()
                    return
                if not path.startswith("/api/"):
                    raise CockpitRefusal("NOT_FOUND", status=404)
                guard_fetch_site(self.headers)
                principal = self._require_principal(path)
                if path == "/api/state":
                    self._json(200, runtime.snapshot())
                elif path == "/api/bus/inbox":
                    self._inbox(query, principal)
                elif path == "/api/stream/events":
                    self._events(query)
                else:
                    raise CockpitRefusal("NOT_FOUND", status=404)
            except CockpitRefusal as exc:
                self._refuse(exc)

        def _auth_redirect(self, query: Mapping[str, List[str]]) -> None:
            code = (query.get("code") or [""])[0]
            sid = runtime.auth.redeem_code(code) if code else None
            if sid is None:
                raise CockpitRefusal("AUTH_REQUIRED", "bootstrap code", 401)
            self._set_session_redirect(sid)

        def _set_session_redirect(self, sid: str) -> None:
            cookie = f"{auth_cfg['session_cookie']}={sid}; HttpOnly; SameSite=Strict; Path=/"
            self._send(303, b"", "text/plain; charset=utf-8", {"Location": "/", "Set-Cookie": cookie})

        def _index(self) -> None:
            sid = parse_cookies(single_header(self.headers, "Cookie")).get(auth_cfg["session_cookie"])
            if not runtime.auth.session_ok(sid) and auth_cfg["mode"] == "trusted_loopback":
                nav_ok = (single_header(self.headers, "Sec-Fetch-Site") in ("none", "same-origin")
                          and single_header(self.headers, "Sec-Fetch-Mode") == "navigate"
                          and single_header(self.headers, "Sec-Fetch-Dest") == "document"
                          and single_header(self.headers, auth_cfg["bus_token_header"]) is None)
                if nav_ok:
                    self._set_session_redirect(runtime.auth.mint_session())
                    return
            csrf = runtime.auth.csrf_for(sid) if runtime.auth.session_ok(sid) and sid else ""
            self._send(200, runtime.render_index(csrf), "text/html; charset=utf-8")

        def _inbox(self, query: Mapping[str, List[str]], principal: Tuple[str, str, Optional[str]]) -> None:
            allowed = {"after", "limit", "session"}
            if set(query) - allowed or any(len(v) != 1 for v in query.values()):
                raise CockpitRefusal("QUERY_INVALID", status=400)
            try:
                after = int(query.get("after", ["0"])[0])
                limit = int(query["limit"][0]) if "limit" in query else None
            except ValueError:
                raise CockpitRefusal("QUERY_INVALID", status=400) from None
            kind, who, _ = principal
            if "session" in query and kind == "bus":
                raise CockpitRefusal("FORBIDDEN", status=403)
            session = query["session"][0] if "session" in query else who
            self._json(200, runtime.bus.inbox(session, after=after, limit=limit, requester=who))

        def _events(self, query: Mapping[str, List[str]]) -> None:
            once = (query.get("once") or ["0"])[0] == "1"
            runtime.publish_state()
            bands = runtime.hub.subscribe()
            heartbeat = float(cfg["server"]["heartbeat_seconds"])
            self.send_response(200)
            for name, value in {**security_headers(runtime.csp), "Content-Type": "text/event-stream",
                                "Cache-Control": "no-cache"}.items():
                self.send_header(name, value)
            self.end_headers()
            self.close_connection = True
            idle = 0.0
            try:
                while not runtime.stopping.is_set():
                    items = bands.drain(timeout=0 if once else 1.0)
                    for event, data in items:
                        self.wfile.write(sse_frame(data, event=event))
                    self.wfile.flush()
                    if once:
                        return
                    idle = 0.0 if items else idle + 1.0
                    if idle >= heartbeat:
                        runtime.publish_state()
                        self.wfile.write(SSE_HEARTBEAT)
                        self.wfile.flush()
                        idle = 0.0
            except (BrokenPipeError, ConnectionResetError):
                return
            finally:
                runtime.hub.unsubscribe(bands)

        # -- POST --------------------------------------------------------
        def do_POST(self) -> None:  # noqa: N802 - stdlib signature
            path = urlsplit(self.path).path
            unread = True
            try:
                guard_host(self.headers, self.port, allowed_hosts)
                if path not in ROUTES_POST:
                    raise CockpitRefusal("NOT_FOUND", status=404)
                size = guard_size(self.headers, int(cfg["server"]["max_body_bytes"]))
                guard_origin(self.headers, self.port, allowed_hosts)
                guard_fetch_site(self.headers)
                kind, who, sid = self._require_principal(path)
                if kind == "cookie":
                    supplied = single_header(self.headers, auth_cfg["csrf_header"]) or ""
                    if not hmac.compare_digest(supplied, runtime.auth.csrf_for(sid or "")):
                        raise CockpitRefusal("CSRF_REFUSED", status=403)
                if kind == "bus" and path not in BUS_ROUTES:
                    raise CockpitRefusal("AUTH_REQUIRED", status=401)
                raw = self.rfile.read(size)
                unread = False
                body = strict_json_object(raw)
                validate_body_schema(body, BODY_SCHEMAS[path])
                self._json(200, self._dispatch(path, body, who))
            except CockpitRefusal as exc:
                if unread:
                    drain_rejected_post(self, drain_limits)
                self._refuse(exc)
            except LedgerError as exc:
                self._refuse(CockpitRefusal("LEDGER_UNAVAILABLE", exc.code, 507))

        def _dispatch(self, path: str, body: Mapping[str, Any], who: str) -> Dict[str, Any]:
            if path == "/api/bus/send":
                return runtime.bus.send(who, body["to"], body["kind"], body["body"], key=body.get("key"),
                                        reply_to=body.get("reply_to"))
            if path == "/api/bus/ack":
                return runtime.bus.ack(who, body["id"])
            if who != runtime.bus.operator:
                raise CockpitRefusal("FORBIDDEN", status=403)
            if path == "/api/quarry/propose":
                return runtime.quarry.propose(body, who)
            if path == "/api/quarry/select":
                return runtime.quarry.select(body["question_id"], body["option_id"], body["feed_sha256"], who,
                                             question_revision=body.get("question_revision"),
                                             custom_note=body.get("custom_note"))
            state, changed = runtime.surface.dispatch(body)
            return {"status": "ok", "surface": state, "changed": changed}

    return Handler


class CockpitServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, runtime: CockpitRuntime, host: str, port: int) -> None:
        bind = validate_bind_host(host)
        if ":" in bind:
            self.address_family = __import__("socket").AF_INET6
        self.runtime = runtime
        super().__init__((bind, port), make_handler(runtime))

    def stop(self) -> None:
        self.runtime.stopping.set()
        self.shutdown()
        self.server_close()


def start_server(runtime: CockpitRuntime, host: str, port: int) -> Tuple[CockpitServer, threading.Thread]:
    server = CockpitServer(runtime, host, port)
    thread = threading.Thread(target=server.serve_forever, name="pwos-cockpit-v2", daemon=True)
    thread.start()
    return server, thread


# ---------------------------------------------------------------------------
# Self-test (real loopback roundtrip, no workspace side effects)
# ---------------------------------------------------------------------------

def _request(port: int, method: str, path: str, *, body: Optional[Mapping[str, Any]] = None,
             headers: Optional[Mapping[str, str]] = None, timeout: float = 10.0) -> Tuple[int, Dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Host": f"127.0.0.1:{port}", **(headers or {})}
        if raw is not None:
            hdrs.setdefault("Content-Type", "application/json")
            hdrs["Content-Length"] = str(len(raw))
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, {k: v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def sample_proposal(contract: Mapping[str, Any], question_id: str = "q-sample") -> Dict[str, Any]:
    """Neutral two-option proposal that satisfies the configured axis contract."""
    def option(option_id: str, label: str, values: Sequence[int]) -> Dict[str, Any]:
        facets = [{"facet": a["id"], "value": v, "weight": float(Decimal(str(a["weight_pct"])) / Decimal(100)),
                   "basis": "estimate", "reason": f"sample {a['id']}"} for a, v in zip(contract["axes"], values)]
        score = compute_option_score(facets)
        return {"option_id": option_id, "label": label, "summary": label, "facets": facets,
                "computed": {"score": float(score)}}

    n = len(contract["axes"])
    return {"question_id": question_id, "title": "Sample decision",
            "options": [option("opt-a", "Option A", [80] * n), option("opt-b", "Option B", [60] * n)]}


def run_selftest(cfg: Mapping[str, Any]) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    state_dir = Path(tempfile.mkdtemp(prefix="pwos-cockpit-selftest-"))
    try:
        runtime = CockpitRuntime(cfg, state_dir)
        server, _ = start_server(runtime, str(cfg["server"]["host"]), 0)
        port = int(server.server_address[1])
        origin = {"Origin": f"http://127.0.0.1:{port}"}
        bearer = {"Authorization": "Bearer " + runtime.auth.token_path.read_text(encoding="utf-8").strip()}
        try:
            def check(name: str, ok: bool, observed: Any) -> None:
                checks.append({"check": name, "ok": bool(ok), "observed": observed})

            status, _, raw = _request(port, "GET", "/api/health")
            check("health_ok", status == 200 and json.loads(raw)["status"] == "ok", status)
            status, _, _ = _request(port, "GET", "/api/health", headers={"Host": "attacker.invalid"})
            check("foreign_host_refused", status == 403, status)
            status, _, raw = _request(port, "POST", "/api/surface", body={"type": "open-replay"}, headers=origin)
            check("unauthenticated_post_refused", status == 401, json.loads(raw).get("error"))
            status, _, raw = _request(port, "POST", "/api/surface", body={"type": "open-replay"}, headers=bearer)
            check("missing_origin_refused", status == 403, json.loads(raw).get("error"))
            status, _, raw = _request(port, "POST", "/api/surface", body={"type": "open-replay", "label": "demo"},
                                      headers={**bearer, **origin})
            check("authorized_post_ok", status == 200 and json.loads(raw)["surface"]["kind"] == "replay", status)
            status, _, raw = _request(port, "POST", "/api/quarry/propose", body=sample_proposal(cfg["quarry"]),
                                      headers={**bearer, **origin})
            check("quarry_propose_ok", status == 200, status)
            status, hdrs, raw = _request(port, "GET", "/api/stream/events?once=1", headers=bearer)
            check("sse_snapshot", status == 200 and b"event: state" in raw
                  and hdrs.get("Content-Type", "").startswith("text/event-stream"), status)
            status, hdrs, raw = _request(port, "GET", "/")
            check("csp_names_inline_script", status == 200 and "'sha256-" in hdrs.get("Content-Security-Policy", ""), status)
        finally:
            server.stop()
        return {"ok": all(c["ok"] for c in checks), "checks": checks, "port": port,
                "ledger_verify": HashChainLedger(state_dir / "choices.jsonl").verify()}
    finally:
        shutil.rmtree(state_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos cockpit-v2", description=__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan", help="Print the effective configuration (zero side effects)")
    sub.add_parser("selftest", help="Start on an ephemeral loopback port, exercise guards and SSE, stop")
    keymap = sub.add_parser("keymap", help="Print the normalized per-OS keybinding table")
    keymap.add_argument("--platform", choices=("windows", "linux", "darwin", "all"), default="all")
    serve = sub.add_parser("serve", help="Serve the cockpit on the configured loopback host and port")
    serve.add_argument("--print-bootstrap", action="store_true", help="Mint and print a single-use bootstrap URL")
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise CockpitRefusal("CONFIG_REQUIRED", "--config-json")
        cfg = load_config(args.config_json, args.input_json, args.manual_set)
        if args.command == "plan":
            print(json.dumps({"ok": True, "mode": "plan", "config": cfg}, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        if args.command == "keymap":
            platforms = ("windows", "linux", "darwin") if args.platform == "all" else (args.platform,)
            print(json.dumps({"ok": True, "keymaps": [platform_keymap(cfg["keybindings"], cfg["keymap"], p)
                                                       for p in platforms]}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "selftest":
            receipt = run_selftest(cfg)
            print(json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True))
            return 0 if receipt["ok"] else 1
        runtime = CockpitRuntime(cfg, Path(cfg["server"]["state_dir"]))
        try:
            server = CockpitServer(runtime, str(cfg["server"]["host"]), int(cfg["server"]["port"]))
        except OSError as exc:
            # A held port is an observed refusal, not a crash: report it and leave the holder alone.
            raise CockpitRefusal("BIND_FAILED", f"{cfg['server']['host']}:{cfg['server']['port']}: {exc.strerror or exc}") from exc
        host, port = server.server_address[0], server.server_address[1]
        shown_host = f"[{host}]" if ":" in str(host) else host
        info: Dict[str, Any] = {"ok": True, "base_url": f"http://{shown_host}:{port}/",
                                "token_file": runtime.auth.token_path.as_posix()}
        if args.print_bootstrap:
            info["bootstrap_url"] = f"http://{shown_host}:{port}/auth?code={runtime.auth.mint_bootstrap_code()}"
        print(json.dumps(info, ensure_ascii=False), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            runtime.stopping.set()
            server.server_close()
        return 0
    except (CockpitRefusal, ConfigRefusal) as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}), file=sys.stderr)
        return 2
    except LedgerError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
