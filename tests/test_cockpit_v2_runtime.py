# SPDX-License-Identifier: Apache-2.0
"""Tests for the generalized Cockpit v2 control-plane skeleton."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import zlib
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import pytest

from patchwork_os import cockpit_v2_runtime as cv
from patchwork_os.config_loader import ConfigRefusal
from patchwork_os.hash_chain_ledger import HashChainLedger

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / "config" / "cockpit_v2.example.json"


class Clock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def cfg() -> Dict[str, Any]:
    return cv.load_config(CONFIG)


def _limits(cfg: Dict[str, Any], **overrides: Any) -> Dict[str, Any]:
    limits = copy.deepcopy(cfg["bus"])
    limits.update(overrides)
    return limits


def _mailbox(tmp_path: Path, cfg: Dict[str, Any], clock: Clock, **overrides: Any) -> cv.Mailbox:
    box = cv.Mailbox(HashChainLedger(tmp_path / "bus.jsonl"), _limits(cfg, **overrides), clock=clock)
    for sid in ("agent-a", "agent-b", "agent-c"):
        box.register_session(sid)
    return box


# ---------------------------------------------------------------------------
# configuration and loopback
# ---------------------------------------------------------------------------

def test_config_precedence_locked_keys_and_contract_refusals(tmp_path: Path) -> None:
    cfg = cv.load_config(CONFIG, {"bus": {"rate_per_min": 5}}, ["server.heartbeat_seconds=3"])
    assert cfg["bus"]["rate_per_min"] == 5 and cfg["server"]["heartbeat_seconds"] == 3
    assert cfg["_config_provenance"]["effective_sha256"].startswith("sha256:")
    for pairs in (["authority=full_control"], ["allowed_hosts=0.0.0.0"], ["csp_policy=none"]):
        with pytest.raises(ConfigRefusal) as exc:
            cv.load_config(CONFIG, None, pairs)
        assert exc.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"
    with pytest.raises(ConfigRefusal) as exc_in:
        cv.load_config(CONFIG, {"allowed_hosts": ["0.0.0.0"]})
    assert exc_in.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"
    with pytest.raises(cv.CockpitRefusal) as exc_bind:
        cv.load_config(CONFIG, None, ["server.host=0.0.0.0"])
    assert exc_bind.value.code == "NON_LOOPBACK_BIND_REFUSED"
    with pytest.raises(cv.CockpitRefusal) as exc_keys:
        cv.load_config(CONFIG, {"keybindings": {"copy": "Ctrl+Shift+C", "paste": "ctrl+shift+c"}})
    assert exc_keys.value.code == "KEYBINDINGS_INVALID"
    with pytest.raises(cv.CockpitRefusal) as exc_axes:
        cv.load_config(CONFIG, None, ['quarry.axes=[{"id":"a","weight_pct":50},{"id":"b","weight_pct":40},{"id":"c","weight_pct":5}]'])
    assert exc_axes.value.code == "QUARRY_AXES_INVALID"


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.5", "::", "example-host", ""])
def test_bind_guard_refuses_non_loopback(host: str) -> None:
    with pytest.raises(cv.CockpitRefusal) as exc:
        cv.validate_bind_host(host)
    assert exc.value.code == "NON_LOOPBACK_BIND_REFUSED"


def test_bind_guard_accepts_loopback() -> None:
    assert cv.validate_bind_host("localhost") == "127.0.0.1"
    assert cv.validate_bind_host("127.0.0.1") == "127.0.0.1"
    assert cv.validate_bind_host("::1") == "::1"


# ---------------------------------------------------------------------------
# request guards: each one killed individually
# ---------------------------------------------------------------------------

GOOD = {"Host": "127.0.0.1:4100", "Content-Length": "10", "Origin": "http://127.0.0.1:4100", "Sec-Fetch-Site": "same-origin"}
HOSTS = ["127.0.0.1", "localhost", "::1"]


def _run_guards(headers: Dict[str, str]) -> None:
    cv.guard_host(headers, 4100, HOSTS)
    cv.guard_size(headers, 64)
    cv.guard_origin(headers, 4100, HOSTS)
    cv.guard_fetch_site(headers)


@pytest.mark.parametrize("mutation,code,status", [
    ({"Host": "attacker.invalid:4100"}, "HOST_REFUSED", 403),
    ({"Content-Length": None}, "LENGTH_REQUIRED", 411),
    ({"Content-Length": "abc"}, "LENGTH_REQUIRED", 411),
    ({"Content-Length": "65"}, "BODY_TOO_LARGE", 413),
    ({"Origin": None}, "ORIGIN_REFUSED", 403),
    ({"Origin": "http://evil.invalid"}, "ORIGIN_REFUSED", 403),
    ({"Sec-Fetch-Site": "cross-site"}, "FETCH_SITE_REFUSED", 403),
    ({"Sec-Fetch-Site": "same-site"}, "FETCH_SITE_REFUSED", 403),
])
def test_each_guard_refuses_only_its_own_violation(mutation: Dict[str, Any], code: str, status: int) -> None:
    _run_guards(dict(GOOD))  # the unmutated request passes every guard
    headers = {k: v for k, v in {**GOOD, **mutation}.items() if v is not None}
    with pytest.raises(cv.CockpitRefusal) as exc:
        _run_guards(headers)
    assert (exc.value.code, exc.value.status) == (code, status)


def test_ipv6_host_and_duplicate_header_counts_as_absent() -> None:
    cv.guard_host({"Host": "[::1]:4100"}, 4100, HOSTS)

    class Dup:
        def get_all(self, name: str) -> List[str]:
            return ["127.0.0.1:4100", "127.0.0.1:4100"] if name == "Host" else []

    with pytest.raises(cv.CockpitRefusal) as exc:
        cv.guard_host(Dup(), 4100, HOSTS)
    assert exc.value.code == "HOST_REFUSED"


def test_closed_body_schema_and_strict_json() -> None:
    schema = cv.BODY_SCHEMAS["/api/quarry/select"]
    base = {"question_id": "q", "option_id": "o", "feed_sha256": "f"}
    cv.validate_body_schema(base, schema)
    cases = [({**base, "extra": 1}, "UNKNOWN_KEY:extra"), ({"question_id": "q", "option_id": "o"}, "MISSING_KEY:feed_sha256"),
             ({**base, "question_revision": True}, "WRONG_TYPE:question_revision"), ({**base, "option_id": 3}, "WRONG_TYPE:option_id")]
    for body, code in cases:
        with pytest.raises(cv.CockpitRefusal) as exc:
            cv.validate_body_schema(body, schema)
        assert exc.value.code == code
    for raw, code in ((b'{"a":1,"a":2}', "JSON_INVALID"), (b'{"a":NaN}', "JSON_INVALID"), (b"[1]", "JSON_NOT_AN_OBJECT"), (b"\xff", "JSON_INVALID")):
        with pytest.raises(cv.CockpitRefusal) as exc:
            cv.strict_json_object(raw)
        assert exc.value.code == code


def test_asset_has_single_inline_script_hashed_into_csp_and_no_network_urls(cfg: Dict[str, Any]) -> None:
    html = cv.load_asset_html()
    assert html == (REPO_ROOT / "src" / "patchwork_os" / "assets" / "cockpit_v2.html").read_text(encoding="utf-8")
    script = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
    assert len(script) == 1
    import base64

    expected = "'sha256-" + base64.b64encode(hashlib.sha256(script[0].encode("utf-8")).digest()).decode() + "'"
    assert cv.inline_script_sha256(html) == expected
    csp = cv.build_csp(cfg["csp_policy"], expected)
    assert f"script-src 'self' {expected}" in csp and "frame-ancestors 'none'" in csp and "unsafe-eval" not in csp
    assert "http://" not in html and "https://" not in html and "src=" not in html.lower()
    assert 'content="__PWOS_CSRF__"' in html
    with pytest.raises(cv.CockpitRefusal) as exc:
        cv.inline_script_sha256(html + "<script>alert(1)</script>")
    assert exc.value.code == "ASSET_SCRIPT_CONTRACT_INVALID"


# ---------------------------------------------------------------------------
# pull-only mailbox
# ---------------------------------------------------------------------------

def test_mailbox_send_idempotency_conflict_restart_and_chain(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    clock = Clock()
    box = _mailbox(tmp_path, cfg, clock)
    r1 = box.send("agent-a", "agent-b", "request", "run the checks", key="k1")
    assert r1["status"] == "ok" and r1["seq"] == 1 and len(r1["sha256"]) == 64
    assert box.send("agent-a", "agent-b", "request", "run the checks", key="k1") == r1
    with pytest.raises(cv.CockpitRefusal) as exc:
        box.send("agent-a", "agent-b", "request", "changed body", key="k1")
    assert (exc.value.code, exc.value.status) == ("KEY_CONFLICT", 409)
    restarted = _mailbox(tmp_path, cfg, clock)
    assert restarted.send("agent-a", "agent-b", "request", "run the checks", key="k1") == r1
    with pytest.raises(cv.CockpitRefusal):
        restarted.send("agent-a", "agent-b", "request", "changed body", key="k1")
    assert HashChainLedger(tmp_path / "bus.jsonl").verify() == {"ok": True, "rows": 1, "error": None, "torn_tail": False}


@pytest.mark.parametrize("body,kind,key,code", [
    ("", "request", None, "BODY_INVALID"),
    ("x" * 4001, "request", None, "BODY_INVALID"),
    ("bell\x07", "request", None, "BODY_INVALID"),
    ("bidi\u202eoverride", "request", None, "BODY_INVALID"),
    ("fine", "shout", None, "KIND_INVALID"),
    ("fine", "request", "", "KEY_INVALID"),
    ("fine", "request", "k" * 129, "KEY_INVALID"),
    ("fine", "request", "bad\nkey", "KEY_INVALID"),
])
def test_mailbox_input_refusals(tmp_path: Path, cfg: Dict[str, Any], body: str, kind: str, key: Any, code: str) -> None:
    box = _mailbox(tmp_path, cfg, Clock())
    with pytest.raises(cv.CockpitRefusal) as exc:
        box.send("agent-a", "agent-b", kind, body, key=key)
    assert exc.value.code == code
    assert box.send("agent-a", "agent-b", "fyi", "tab\tand\nnewline are allowed")["status"] == "ok"


def test_mailbox_identity_target_and_reply_depth(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    box = _mailbox(tmp_path, cfg, Clock(), pingpong_max_alternations=100, rate_per_min=100)
    with pytest.raises(cv.CockpitRefusal) as exc_auth:
        box.send("ghost", "agent-b", "request", "hi")
    assert (exc_auth.value.code, exc_auth.value.status) == ("AUTH_REQUIRED", 401)
    with pytest.raises(cv.CockpitRefusal) as exc_nf:
        box.send("agent-a", "ghost", "request", "hi")
    assert (exc_nf.value.code, exc_nf.value.status) == ("NOT_FOUND", 404)
    parent = box.send("agent-a", "agent-b", "request", "depth 0")
    with pytest.raises(cv.CockpitRefusal) as exc_wrong:
        box.send("agent-c", "agent-a", "reply", "not the recipient", reply_to=parent["id"])
    assert exc_wrong.value.code == "NOT_FOUND"
    sender, target = "agent-b", "agent-a"
    for expected_depth in range(1, 7):
        parent = box.send(sender, target, "reply", f"depth {expected_depth}", reply_to=parent["id"])
        assert parent["depth"] == expected_depth
        sender, target = target, sender
    with pytest.raises(cv.CockpitRefusal) as exc_depth:
        box.send(sender, target, "reply", "depth 7", reply_to=parent["id"])
    assert (exc_depth.value.code, exc_depth.value.status) == ("LOOP_DEPTH", 429)
    box.end_session("agent-c")
    with pytest.raises(cv.CockpitRefusal):
        box.send("agent-a", "agent-c", "fyi", "ended target")


def test_mailbox_pingpong_freeze_rate_and_inbox_full(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    clock = Clock()
    box = _mailbox(tmp_path, cfg, clock, pingpong_max_alternations=1, pingpong_window_seconds=120)
    box.send("agent-a", "agent-b", "fyi", "1")
    box.send("agent-b", "agent-a", "fyi", "2")
    with pytest.raises(cv.CockpitRefusal) as exc:
        box.send("agent-a", "agent-b", "fyi", "3")
    assert (exc.value.code, exc.value.status) == ("THREAD_FROZEN", 409)
    with pytest.raises(cv.CockpitRefusal):
        box.send("agent-b", "agent-a", "fyi", "frozen both ways")
    clock.now += 121
    assert box.send("agent-a", "agent-b", "fyi", "after window")["status"] == "ok"

    rate_box = _mailbox(tmp_path / "rate", cfg, Clock(), rate_per_min=3, pingpong_max_alternations=100)
    for i in range(3):
        rate_box.send("agent-a", "agent-b", "fyi", f"m{i}")
    with pytest.raises(cv.CockpitRefusal) as exc_rate:
        rate_box.send("agent-a", "agent-c", "fyi", "m3")
    assert (exc_rate.value.code, exc_rate.value.status) == ("RATE_LIMITED", 429)

    full_box = _mailbox(tmp_path / "full", cfg, Clock(), inbox_max_unread=2, rate_per_min=100)
    full_box.send("agent-a", "agent-c", "fyi", "1")
    full_box.send("agent-b", "agent-c", "fyi", "2")
    with pytest.raises(cv.CockpitRefusal) as exc_full:
        full_box.send("operator", "agent-c", "fyi", "3")
    assert (exc_full.value.code, exc_full.value.status) == ("INBOX_FULL", 429)


def test_mailbox_ack_ownership_inbox_paging_and_reads_never_write(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    box = _mailbox(tmp_path, cfg, Clock(), rate_per_min=100)
    ids = [box.send("agent-a", "agent-b", "fyi", f"note {i}")["id"] for i in range(5)]
    ledger_path = tmp_path / "bus.jsonl"
    before = ledger_path.read_bytes()
    page = box.inbox("agent-b", after=0, limit=2, requester="agent-b")
    assert [m["seq"] for m in page["messages"]] == [1, 2] and page["has_more"] and page["next_after"] == 2
    assert box.inbox("agent-b", after=2, limit=50)["has_more"] is False
    box.summary()
    assert ledger_path.read_bytes() == before
    for kwargs in ({"limit": 0}, {"limit": 51}, {"after": -1}):
        with pytest.raises(cv.CockpitRefusal) as exc_q:
            box.inbox("agent-b", **kwargs)
        assert exc_q.value.code == "QUERY_INVALID"
    with pytest.raises(cv.CockpitRefusal) as exc_peek:
        box.inbox("agent-b", requester="agent-c")
    assert exc_peek.value.code == "FORBIDDEN"
    with pytest.raises(cv.CockpitRefusal) as exc_ack:
        box.ack("agent-c", ids[0])
    assert (exc_ack.value.code, exc_ack.value.status) == ("FORBIDDEN", 403)
    first = box.ack("agent-b", ids[0])
    assert box.ack("agent-b", ids[0]) == first
    assert box.ack("operator", ids[1])["acked"] is True
    assert box.inbox("agent-b")["unread"] == 3
    with pytest.raises(cv.CockpitRefusal) as exc_missing:
        box.ack("operator", "does-not-exist")
    assert exc_missing.value.code == "NOT_FOUND"


def test_bus_tokens_expire_and_revoke(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    clock = Clock()
    box = cv.Mailbox(HashChainLedger(tmp_path / "bus.jsonl"), cfg["bus"], clock=clock)
    token = box.register_session("agent-x", ttl_seconds=10)
    assert token.startswith("pwosb1.") and box.session_for_token(token) == "agent-x"
    clock.now += 11
    assert box.session_for_token(token) is None
    token2 = box.register_session("agent-y")
    box.end_session("agent-y")
    assert box.session_for_token(token2) is None


def test_runtime_refuses_corrupt_ledger(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    box = _mailbox(tmp_path, cfg, Clock())
    box.send("agent-a", "agent-b", "fyi", "one")
    box.send("agent-a", "agent-b", "fyi", "two")
    path = tmp_path / "bus.jsonl"
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"one", b"0ne", 1))
    assert HashChainLedger(path).verify()["ok"] is False
    with pytest.raises(cv.CockpitRefusal) as exc:
        cv.CockpitRuntime(cfg, tmp_path)
    assert exc.value.code == "LEDGER_CORRUPT"


# ---------------------------------------------------------------------------
# live-pane worktree ownership guard
# ---------------------------------------------------------------------------

SESSION = "pwos-0123abcd"


def _wt(tmp_path: Path) -> Dict[str, Any]:
    root = tmp_path / "worktrees"
    (root / SESSION).mkdir(parents=True)
    return {"worktree_root": str(root), "cwd": str(root / SESSION), "workspace": "worktree", "session": SESSION}


def _obs(**overrides: Any) -> Dict[str, Any]:
    base = {"dest_is_dir": True, "inventory": [{"session_name": "other", "cwd": "/"}],
            "marker": {"owner": "patchwork-os", "session": SESSION, "base_head": "abc"},
            "git": {"ok": True, "status": "", "stash": "", "head": "abc"}}
    base.update(overrides)
    return base


def test_worktree_decision_table_rows(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    wt_cfg = cfg["worktree"]
    req = _wt(tmp_path)
    dest = req["cwd"]
    decide = cv.decide_worktree_reclaim
    assert decide({**req, "workspace": "foreign-workspace"}, _obs(), wt_cfg) == {}
    assert decide({**req, "cwd": ""}, _obs(), wt_cfg) == {}
    assert decide({**req, "session": "pwos-zzzz"}, _obs(), wt_cfg) == {}
    assert decide({**req, "cwd": str(Path(dest).parent / "pwos-ffffffff")}, _obs(), wt_cfg) == {}
    assert decide(req, _obs(dest_is_dir=False), wt_cfg)["worktree_status"] == "not_found"
    unknown = decide(req, _obs(inventory="unknown"), wt_cfg)
    assert unknown["worktree_status"] == "check_failed" and unknown["reason"] == "pane_inventory_unknown"
    same_session = decide(req, _obs(inventory=[{"session_name": SESSION, "cwd": "/"}]), wt_cfg)
    assert same_session["worktree_status"] == "live_pane_refused"
    nested = decide(req, _obs(inventory=[{"session_name": "foreign", "cwd": str(Path(dest) / "sub")}]), wt_cfg)
    assert nested["worktree_status"] == "live_pane_refused"
    assert decide(req, _obs(marker=None), wt_cfg)["worktree_status"] == "unowned_skipped"
    assert decide(req, _obs(marker="unparsable"), wt_cfg)["worktree_status"] == "unowned_skipped"
    assert decide(req, _obs(marker={"owner": "someone-else", "session": SESSION}), wt_cfg)["worktree_status"] == "unowned_skipped"
    assert decide(req, _obs(git={"ok": False}), wt_cfg)["worktree_status"] == "check_failed"
    assert decide(req, _obs(git={"ok": True, "status": "?? new.txt", "stash": "", "head": "abc"}), wt_cfg)["worktree_status"] == "preserved_dirty"
    assert decide(req, _obs(git={"ok": True, "status": "", "stash": "stash@{0}", "head": "abc"}), wt_cfg)["worktree_status"] == "preserved_dirty"
    assert decide(req, _obs(git={"ok": True, "status": "", "stash": "", "head": "def"}), wt_cfg)["worktree_status"] == "preserved_dirty"
    assert decide(req, _obs(), wt_cfg)["worktree_status"] == "prune_eligible"


def test_worktree_guard_closes_unresolvable_pane_cwd_gap(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    req = _wt(tmp_path)
    for cwd in ("bad\x00path", "", None):
        verdict = cv.decide_worktree_reclaim(req, _obs(inventory=[{"session_name": "foreign", "cwd": cwd}]), cfg["worktree"])
        assert verdict["worktree_status"] == "check_failed" and verdict["reason"] == "pane_cwd_unresolvable"


def test_worktree_executor_rechecks_inventory_before_removal(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    wt_cfg = cfg["worktree"]
    req = _wt(tmp_path)
    dest = Path(req["cwd"])
    cv.write_worktree_marker(dest, SESSION, wt_cfg, "abc")
    clean = lambda d: {"ok": True, "status": "", "stash": "", "head": "abc"}  # noqa: E731
    calls = {"n": 0}

    def racing_inventory() -> Any:
        calls["n"] += 1
        return [] if calls["n"] == 1 else [{"session_name": "late", "cwd": str(dest)}]

    raced = cv.reclaim_worktree(req, wt_cfg, inventory_provider=racing_inventory, git_probe=clean)
    assert raced["worktree_status"] == "live_pane_refused" and dest.is_dir() and calls["n"] == 2

    def failing_remover(path: Path) -> None:
        raise PermissionError("locked")

    failed = cv.reclaim_worktree(req, wt_cfg, inventory_provider=lambda: [], git_probe=clean, remover=failing_remover)
    assert failed["worktree_status"] == "prune_failed" and dest.is_dir()

    done = cv.reclaim_worktree(req, wt_cfg, inventory_provider=lambda: [], git_probe=clean)
    assert done == {**done, "worktree_reclaimed": True, "worktree_status": "pruned_clean"} and not dest.exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="git executable not available")
def test_worktree_executor_with_real_git_probe(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    wt_cfg = cfg["worktree"]
    req = _wt(tmp_path)
    dest = Path(req["cwd"])
    env = {**os.environ, "GIT_AUTHOR_NAME": "pwos", "GIT_AUTHOR_EMAIL": "pwos@example.invalid",
           "GIT_COMMITTER_NAME": "pwos", "GIT_COMMITTER_EMAIL": "pwos@example.invalid"}

    def git(*argv: str) -> str:
        return subprocess.run(["git", "-C", str(dest), *argv], check=True, capture_output=True, env=env, shell=False).stdout.decode().strip()

    git("init", "-q")
    empty = cv.reclaim_worktree(req, wt_cfg, inventory_provider=lambda: [])
    assert empty["worktree_status"] == "unowned_skipped"
    cv.write_worktree_marker(dest, SESSION, wt_cfg, "unset")
    unborn = cv.reclaim_worktree(req, wt_cfg, inventory_provider=lambda: [])
    assert unborn["worktree_status"] == "check_failed"  # rev-parse HEAD fails on an unborn branch
    (dest / "a.txt").write_text("a\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-q", "-m", "init")
    cv.write_worktree_marker(dest, SESSION, wt_cfg, git("rev-parse", "HEAD"))
    (dest / "untracked.txt").write_text("x\n", encoding="utf-8")
    assert cv.reclaim_worktree(req, wt_cfg, inventory_provider=lambda: [])["worktree_status"] == "preserved_dirty"
    (dest / "untracked.txt").unlink()
    assert cv.reclaim_worktree(req, wt_cfg, inventory_provider=lambda: [])["worktree_status"] == "pruned_clean"
    assert not dest.exists()


# ---------------------------------------------------------------------------
# SSE
# ---------------------------------------------------------------------------

def test_sse_frames_cursor_and_bands() -> None:
    assert cv.sse_frame({"b": 1, "a": 2}, event="state") == b'event: state\ndata: {"a":2,"b":1}\n\n'
    assert cv.sse_frame("x\ny", event_id=7) == b"id: 7\ndata: x\ndata: y\n\n"
    assert cv.SSE_HEARTBEAT == b": ping\n\n"
    with pytest.raises(cv.CockpitRefusal):
        cv.sse_frame("x", event="bad\nevent")
    assert cv.parse_resume_cursor("1", "2") == 2
    assert cv.parse_resume_cursor(None, None) == 0
    for after, lei in (("abc", None), (None, "abc"), ("1" * 21, None), ("-1", None)):
        with pytest.raises(cv.CockpitRefusal) as exc:
            cv.parse_resume_cursor(after, lei)
        assert (exc.value.code, exc.value.status) == ("CURSOR_INVALID", 400)

    bands = cv.EventBands(32)
    for i in range(5):
        bands.put_state({"n": i})
        bands.put_typed("bus_ack", {"seq": i})
    drained = bands.drain()
    assert drained[0] == ("state", {"n": 4}) and [d["seq"] for _, d in drained[1:]] == [0, 1, 2, 3, 4]

    bands.put_state({"n": "only"})
    for i in range(40):
        bands.put_typed("bus_ack", {"seq": i})
    drained = bands.drain()
    assert len(drained) == 33 and [d["seq"] for _, d in drained[1:]] == list(range(8, 40)) and bands.dropped == 8

    hub = cv.EventHub(4)
    sub = hub.subscribe()
    assert hub.publish_state({"x": 1, "ts": 1}) is True
    assert hub.publish_state({"x": 1, "ts": 2}) is False
    assert sub.drain() == [("state", {"x": 1, "ts": 1})]


# ---------------------------------------------------------------------------
# keybindings
# ---------------------------------------------------------------------------

def test_chord_normalization_and_handler(cfg: Dict[str, Any]) -> None:
    b = cfg["keybindings"]
    assert cv.normalize_chord(code="KeyC", key="C", ctrl=True, shift=True) == "Ctrl+Shift+C"
    assert cv.normalize_chord(code="KeyC", key="c", shift=True, ctrl=True) == "Ctrl+Shift+C"
    assert cv.normalize_chord(code="KeyV", key="\u221a", alt=True) == "Alt+V"  # macOS Option+V symbol
    assert cv.normalize_chord(code="KeyC", key="\u0441", ctrl=True, shift=True) == "Ctrl+Shift+C"  # non-Latin layout
    assert cv.normalize_chord(code="ShiftLeft", key="Shift", shift=True) == "Shift"
    copy_ev = {"type": "keydown", "code": "KeyC", "key": "C", "ctrlKey": True, "shiftKey": True}
    assert cv.handle_key_event(copy_ev, b) == {"pass_through": False, "action": "copy", "act": True,
                                               "chord": "Ctrl+Shift+C", "prevent_default": True}
    assert cv.handle_key_event({**copy_ev, "repeat": True}, b)["act"] is False
    assert cv.handle_key_event({**copy_ev, "shiftKey": False}, b)["pass_through"] is True  # Ctrl+C reaches the pane
    assert cv.handle_key_event({**copy_ev, "isComposing": True}, b)["pass_through"] is True
    assert cv.handle_key_event({**copy_ev, "type": "keyup"}, b)["pass_through"] is True
    assert cv.handle_key_event({"type": "keydown", "code": "KeyV", "key": "v", "altKey": True}, b)["action"] == "paste_image"
    for bad in ({}, {"copy": ""}, {"copy": "Ctrl+Shift"}, {"copy": "Ctrl+A+B"}, {"a": "Alt+V", "b": "alt+v"}, {"copy": 3}):
        with pytest.raises(cv.CockpitRefusal) as exc:
            cv.validate_keybindings(bad)
        assert exc.value.code == "KEYBINDINGS_INVALID"


def test_per_os_keymap_is_one_chord_set(cfg: Dict[str, Any]) -> None:
    maps = {p: cv.platform_keymap(cfg["keybindings"], cfg["keymap"], p) for p in ("windows", "linux", "darwin")}
    chords = {p: [r["chord"] for r in m["bindings"]] for p, m in maps.items()}
    assert chords["windows"] == chords["linux"] == chords["darwin"] == ["Ctrl+Shift+C", "Ctrl+Shift+V", "Alt+V"]
    assert [r["physical"] for r in maps["darwin"]["bindings"]] == ["Control+Shift+C", "Control+Shift+V", "Option+V"]
    assert maps["darwin"]["native_paste"] == "Command+V" and maps["windows"]["native_paste"] == "Ctrl+V"
    with pytest.raises(cv.CockpitRefusal):
        cv.platform_keymap(cfg["keybindings"], cfg["keymap"], "plan9")


def test_paste_sanitizer_and_key_batches() -> None:
    assert cv.sanitize_paste("a\x1b[31mb\x9bc", bracketed=False) == "a[31mbc"
    assert cv.sanitize_paste("ls\x1b", bracketed=True) == "\x1b[200~ls\x1b[201~"
    batches = cv.split_key_batches("ab\u00e9\u00e9\rcd", 4)
    assert batches == ["ab\u00e9", "\u00e9", "\r", "cd"]
    assert all(len(b.encode("utf-8")) <= 4 for b in batches)
    assert cv.split_key_batches("\r\r", 4096) == ["\r", "\r"]
    with pytest.raises(cv.CockpitRefusal):
        cv.split_key_batches("x", 2)


# ---------------------------------------------------------------------------
# surface registry
# ---------------------------------------------------------------------------

def test_surface_reducer_and_registry_emits_only_on_change() -> None:
    home = cv.SURFACE_HOME
    live = cv.reduce_surface(home, {"type": "open-live", "pane": "%3", "label": "build"})
    assert live == {"kind": "live", "pane": "%3", "label": "build", "auto_width": 0}
    wide = cv.reduce_surface(live, {"type": "set-width", "pane": "%3", "width": 900})
    assert wide["auto_width"] == 900
    assert cv.reduce_surface(wide, {"type": "set-width", "pane": "%9", "width": 10}) == wide
    assert cv.reduce_surface(wide, {"type": "open-live", "pane": "%3"})["auto_width"] == 900
    assert cv.reduce_surface(wide, {"type": "open-live", "pane": "%4"})["auto_width"] == 0
    ended = cv.reduce_surface(wide, {"type": "mark-ended", "pane": "%3"})
    assert ended == {"kind": "ended", "pane": "%3", "label": "build", "auto_width": 900}
    assert cv.reduce_surface(home, {"type": "mark-ended", "pane": "%3"}) == home
    assert cv.reduce_surface(ended, {"type": "set-width", "width": 700})["auto_width"] == 700
    assert cv.reduce_surface(ended, {"type": "close"}) == home
    assert cv.reduce_surface(home, {"type": "set-width", "width": 5}) == home
    assert cv.reduce_surface(home, {"type": "open-live"}) == home
    replay = cv.reduce_surface(home, {"type": "open-replay", "label": "r", "auto_width": 1200})
    assert replay == {"kind": "replay", "pane": None, "label": "r", "auto_width": 1200}
    assert cv.reduce_surface(replay, {"type": "set-width", "pane": "%1", "width": 640})["auto_width"] == 640
    assert cv.reduce_surface(replay, {"type": "unknown"}) == replay

    emitted: List[Dict[str, Any]] = []
    reg = cv.SurfaceRegistry(on_change=emitted.append)
    reg.dispatch({"type": "open-live", "pane": "%1"})
    reg.dispatch({"type": "open-live", "pane": "%1"})
    reg.dispatch({"type": "set-width", "pane": "%1", "width": 0})
    reg.dispatch({"type": "close"})
    assert [e["kind"] for e in emitted] == ["live", "home"]


# ---------------------------------------------------------------------------
# quarry
# ---------------------------------------------------------------------------

def _option(cfg: Dict[str, Any], option_id: str, values: List[float], **extra: Any) -> Dict[str, Any]:
    facets = [{"facet": a["id"], "value": v, "weight": a["weight_pct"] / 100, "basis": "measured", "reason": "observed"}
              for a, v in zip(cfg["quarry"]["axes"], values)]
    return {"option_id": option_id, "label": option_id, "facets": facets,
            "computed": {"score": float(cv.compute_option_score(facets))}, **extra}


def test_quarry_option_contract(cfg: Dict[str, Any]) -> None:
    contract = cfg["quarry"]
    opt = _option(cfg, "a", [90, 95, 85, 80, 92.5])
    assert cv.compute_option_score(opt["facets"]) == Decimal("89.50")
    cv.validate_option(opt, contract)
    cv.validate_option({**opt, "computed": {"score": 89.6}}, contract)  # inside the 0.15 tolerance
    broken = []
    broken.append({**opt, "computed": {"score": 95}})
    broken.append({**opt, "facets": opt["facets"][:4]})
    broken.append({**opt, "facets": list(reversed(opt["facets"]))})
    for idx, patch in ((0, {"value": 101}), (0, {"value": True}), (1, {"weight": 0.30}), (2, {"basis": "guess"}), (3, {"reason": " "})):
        facets = copy.deepcopy(opt["facets"])
        facets[idx].update(patch)
        broken.append({**opt, "facets": facets})
    for bad in broken:
        with pytest.raises(cv.CockpitRefusal) as exc:
            cv.validate_option(bad, contract)
        assert exc.value.code == "QUARRY_SELECTOR_CONTRACT_VIOLATION"
    with pytest.raises(cv.CockpitRefusal) as exc_c:
        cv.validate_option({k: v for k, v in opt.items() if k != "computed"}, contract)
    assert exc_c.value.code == "OPTION_COMPUTED_REQUIRED"
    with pytest.raises(cv.CockpitRefusal):
        cv.validate_proposal({"question_id": "q", "title": "t", "options": [opt]}, contract)
    with pytest.raises(cv.CockpitRefusal):
        cv.validate_proposal({"question_id": "q", "title": "t", "options": [opt, opt]}, contract)


def test_radar_geometry(cfg: Dict[str, Any]) -> None:
    radar = cfg["quarry"]["radar"]
    pts = cv.radar_points([100, 100, 100, 100, 100], **radar)
    assert pts[0] == (210.0, 60.0)
    assert cv.radar_points([0, 0, 0], cx=0, cy=0, max_r=10) == [(0.0, 0.0)] * 3
    assert cv.radar_points([150, -5, 50], cx=0, cy=0, max_r=10)[0] == (0.0, -10.0)
    with pytest.raises(cv.CockpitRefusal) as exc:
        cv.radar_points([1, 2], cx=0, cy=0, max_r=1)
    assert exc.value.code == "RADAR_AXES_INSUFFICIENT"


def test_quarry_two_phase_selection_and_refusals(tmp_path: Path, cfg: Dict[str, Any]) -> None:
    choices, decisions = HashChainLedger(tmp_path / "choices.jsonl"), HashChainLedger(tmp_path / "decisions.jsonl")
    events: List[str] = []
    board = cv.QuarryBoard(choices, decisions, cfg["quarry"], on_event=lambda k, d: events.append(k))
    with pytest.raises(cv.CockpitRefusal) as exc_absent:
        board.select("q1", "a", "x", "operator")
    assert exc_absent.value.code == "QUARRY_ABSENT"
    proposal = {"question_id": "q1", "title": "Pick", "options": [
        _option(cfg, "a", [90, 95, 85, 80, 90]), _option(cfg, "b", [60, 60, 60, 60, 60]),
        _option(cfg, "custom", [50, 50, 50, 50, 50], requires_note=True)]}
    receipt = board.propose(proposal, "operator")
    assert receipt["revision"] == 1 and board.propose(proposal, "operator")["idempotent"] is True
    feed = receipt["feed_sha256"]
    for args, kwargs, code in (
        (("nope", "a", feed), {}, "QUESTION_UNKNOWN"),
        (("q1", "a", feed), {"question_revision": 2}, "REVISION_STALE"),
        (("q1", "a", "0" * 64), {}, "FEED_CHANGED"),
        (("q1", "zzz", feed), {}, "OPTION_UNKNOWN"),
        (("q1", "custom", feed), {}, "CUSTOM_NOTE_REQUIRED"),
        (("q1", "a", feed), {"custom_note": "n" * 501}, "CUSTOM_NOTE_TOO_LONG"),
    ):
        with pytest.raises(cv.CockpitRefusal) as exc:
            board.select(*args, "operator", **kwargs)
        assert exc.value.code == code
    assert decisions.rows() == []  # refusals never write
    chosen = board.select("q1", "a", feed, "operator", question_revision=1)
    assert chosen["decision_seq"] == 1
    assert board.select("q1", "a", feed, "operator")["idempotent"] is True
    with pytest.raises(cv.CockpitRefusal) as exc_done:
        board.select("q1", "b", feed, "operator")
    assert exc_done.value.code == "ALREADY_RESOLVED"
    row = decisions.rows()[0]
    assert row["record_sha256"] == chosen["choice_sha256"] and row["seq"] == 1 and row["option_id"] == "a"
    assert decisions.verify()["ok"] and choices.verify()["rows"] == 2
    assert events == ["quarry_proposed", "quarry_resolved"]
    rebuilt = cv.QuarryBoard(choices, decisions, cfg["quarry"])
    assert rebuilt.public()["q1"]["resolved"] is True and rebuilt.public()["q1"]["choice"] == "a"
    revised = board.propose({**proposal, "title": "Pick again"}, "operator")
    assert revised["revision"] == 2


# ---------------------------------------------------------------------------
# hybrid DOM + VLA
# ---------------------------------------------------------------------------

def _chunk(ctype: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)


def _png(width: int = 2, height: int = 1) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    return cv.PNG_MAGIC + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


def test_png_structural_validation() -> None:
    good = _png()
    assert cv.validate_png(good) == {"ok": True, "code": None, "width": 2, "height": 1}
    bad_crc = bytearray(good)
    bad_crc[30] ^= 0xFF
    cases = {
        "PNG_MAGIC_INVALID": b"GIF89a" + good[6:],
        "PNG_CRC_MISMATCH": bytes(bad_crc),
        "PNG_TRAILING_BYTES": good + b"\x00",
        "PNG_IEND_MISSING": good[: -12],
        "PNG_IHDR_INVALID": _png(width=0),
        "PNG_IDAT_INVALID": cv.PNG_MAGIC + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", b"not zlib") + _chunk(b"IEND", b""),
        "PNG_TRUNCATED": good[:20],
    }
    for code, raw in cases.items():
        assert cv.validate_png(raw)["code"] == code, code


def test_hybrid_verification_never_promotes_dom_to_visual() -> None:
    png = _png()
    digest = hashlib.sha256(png).hexdigest()
    dom_only = cv.classify_hybrid_verification(dom_pass=True)
    assert dom_only["dom"] == "pass" and dom_only["visual"] == "not_run"
    screenshot_only = cv.classify_hybrid_verification(dom_pass=True, png_bytes=png)
    assert screenshot_only["visual"] == "not_run"
    good = json.dumps({"verified": True, "post_png_sha256": "sha256:" + digest, "anchors": ["header", "radar"]})
    assert cv.classify_hybrid_verification(dom_pass=False, png_bytes=png, readback_json=good)["visual"] == "pass"
    variants = {
        "READBACK_SHA_MISMATCH": {"verified": True, "post_png_sha256": "0" * 64, "anchors": ["a", "b"]},
        "READBACK_ANCHORS_INSUFFICIENT": {"verified": True, "image_sha256": digest, "anchors": ["a", "a", " "]},
        "READBACK_NOT_VERIFIED": {"verified": "true", "image_sha256": digest, "anchors": ["a", "b"]},
    }
    for code, doc in variants.items():
        result = cv.classify_hybrid_verification(dom_pass=True, png_bytes=png, readback_json=json.dumps(doc))
        assert result["visual"] == "fail" and code in result["reasons"]
    dup = '{"verified": true, "verified": true, "image_sha256": "%s", "anchors": ["a", "b"]}' % digest
    assert cv.classify_hybrid_verification(dom_pass=True, png_bytes=png, readback_json=dup)["reasons"] == ["READBACK_JSON_INVALID"]
    assert cv.classify_hybrid_verification(dom_pass=True, png_bytes=png + b"x", readback_json=good)["reasons"] == ["PNG_TRAILING_BYTES"]


# ---------------------------------------------------------------------------
# real loopback HTTP roundtrip
# ---------------------------------------------------------------------------

def _raw_http(port: int, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(request)
        chunks = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
            if b"\r\n\r\n" in b"".join(chunks):
                break
    return b"".join(chunks)


@pytest.fixture()
def live(tmp_path: Path, cfg: Dict[str, Any]):
    runtime = cv.CockpitRuntime(cfg, tmp_path / "state")
    server, _ = cv.start_server(runtime, "127.0.0.1", 0)
    try:
        yield runtime, int(server.server_address[1])
    finally:
        server.stop()


def test_http_roundtrip_guards_auth_csrf_and_sse(live: Any) -> None:
    runtime, port = live
    origin = {"Origin": f"http://127.0.0.1:{port}"}
    token_file = runtime.auth.token_path
    assert oct(token_file.stat().st_mode & 0o777) == "0o600" or os.name == "nt"
    bearer = {"Authorization": "Bearer " + token_file.read_text(encoding="utf-8").strip()}

    assert cv._request(port, "GET", "/api/health")[0] == 200
    assert cv._request(port, "GET", "/api/health", headers={"Host": "attacker.invalid"})[0] == 403
    status, _, raw = cv._request(port, "GET", "/api/state")
    assert (status, json.loads(raw)["error"]) == (401, "AUTH_REQUIRED")
    status, hdrs, raw = cv._request(port, "GET", "/api/state", headers=bearer)
    assert status == 200 and json.loads(raw)["authority"] == "observe_and_steer_bounded"
    assert hdrs["Cache-Control"] == "no-store" and hdrs["X-Content-Type-Options"] == "nosniff"
    assert cv._request(port, "GET", "/api/state", headers={**bearer, "Sec-Fetch-Site": "cross-site"})[0] == 403
    assert cv._request(port, "GET", "/api/state", headers={"Authorization": "Bearer wrong"})[0] == 401

    oversize = _raw_http(port, f"POST /api/surface HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 65537\r\n\r\n".encode())
    assert b" 413 " in oversize.split(b"\r\n", 1)[0]
    nolen = _raw_http(port, f"POST /api/surface HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
    assert b" 411 " in nolen.split(b"\r\n", 1)[0]

    status, _, raw = cv._request(port, "POST", "/api/surface", body={"type": "close", "bogus": 1}, headers={**bearer, **origin})
    assert (status, json.loads(raw)["error"]) == (400, "UNKNOWN_KEY:bogus")
    status, _, raw = cv._request(port, "POST", "/api/surface", body={"type": "open-replay", "label": "x"}, headers={**bearer, **origin})
    assert status == 200 and json.loads(raw)["changed"] is True

    # single-use bootstrap -> cookie session -> CSRF meta -> CSRF-checked POST
    code = runtime.auth.mint_bootstrap_code()
    status, hdrs, _ = cv._request(port, "GET", f"/auth?code={code}")
    assert status == 303 and "HttpOnly" in hdrs["Set-Cookie"] and "SameSite=Strict" in hdrs["Set-Cookie"]
    assert cv._request(port, "GET", f"/auth?code={code}")[0] == 401
    cookie = {"Cookie": hdrs["Set-Cookie"].split(";", 1)[0]}
    status, hdrs, page = cv._request(port, "GET", "/", headers=cookie)
    csrf = re.search(rb'name="pwos-csrf" content="([0-9a-f]+)"', page).group(1).decode()
    assert status == 200 and len(csrf) == 64
    assert cv.inline_script_sha256(page.decode("utf-8")) in hdrs["Content-Security-Policy"]
    anonymous_page = cv._request(port, "GET", "/")[2]
    assert b'name="pwos-csrf" content=""' in anonymous_page
    status, _, raw = cv._request(port, "POST", "/api/surface", body={"type": "close"}, headers={**cookie, **origin})
    assert (status, json.loads(raw)["error"]) == (403, "CSRF_REFUSED")
    status, _, raw = cv._request(port, "POST", "/api/surface", body={"type": "close"},
                                 headers={**cookie, **origin, "X-PWOS-CSRF": csrf})
    assert status == 200 and json.loads(raw)["surface"]["kind"] == "home"

    # agent bus token: only bus routes, fetch-site required, no peeking at other inboxes
    agent_token = runtime.bus.register_session("agent-1")
    agent = {"X-PWOS-Bus-Token": agent_token, "Sec-Fetch-Site": "none", **origin}
    status, _, raw = cv._request(port, "POST", "/api/bus/send", body={"to": "operator", "kind": "fyi", "body": "done"}, headers=agent)
    assert status == 200 and json.loads(raw)["from_id"] == "agent-1"
    assert cv._request(port, "POST", "/api/surface", body={"type": "close"}, headers=agent)[0] == 401
    no_site = {k: v for k, v in agent.items() if k != "Sec-Fetch-Site"}
    assert cv._request(port, "POST", "/api/bus/send", body={"to": "operator", "kind": "fyi", "body": "x"}, headers=no_site)[0] == 403
    assert cv._request(port, "GET", "/api/bus/inbox?session=operator", headers=agent)[0] == 403
    status, _, raw = cv._request(port, "GET", "/api/bus/inbox", headers=bearer)
    assert status == 200 and json.loads(raw)["messages"][0]["body"] == "done"
    assert cv._request(port, "GET", "/api/bus/inbox?bogus=1", headers=bearer)[0] == 400

    # quarry through HTTP, then SSE snapshot carries the proposal
    proposal = cv.sample_proposal(runtime.cfg["quarry"])
    status, _, raw = cv._request(port, "POST", "/api/quarry/propose", body=proposal, headers={**bearer, **origin})
    feed = json.loads(raw)["feed_sha256"]
    assert status == 200
    assert cv._request(port, "POST", "/api/quarry/propose", body=proposal, headers=agent)[0] == 401
    status, hdrs, raw = cv._request(port, "GET", "/api/stream/events?once=1", headers=bearer)
    assert status == 200 and hdrs["Content-Type"] == "text/event-stream"
    frame = raw.decode("utf-8").split("\n\n")[0]
    assert frame.startswith("event: state\ndata: ")
    snapshot = json.loads(frame.split("data: ", 1)[1])
    assert snapshot["quarry"]["questions"]["q-sample"]["feed_sha256"] == feed
    status, _, raw = cv._request(port, "POST", "/api/quarry/select",
                                 body={"question_id": "q-sample", "option_id": "opt-a", "feed_sha256": feed},
                                 headers={**cookie, **origin, "X-PWOS-CSRF": csrf})
    assert status == 200 and json.loads(raw)["decision_seq"] == 1


def test_trusted_loopback_mode_mints_cookie_only_for_top_level_navigation(tmp_path: Path) -> None:
    cfg = cv.load_config(CONFIG, None, ["auth.mode=trusted_loopback"])
    runtime = cv.CockpitRuntime(cfg, tmp_path / "state")
    server, _ = cv.start_server(runtime, "127.0.0.1", 0)
    port = int(server.server_address[1])
    try:
        nav = {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        status, hdrs, _ = cv._request(port, "GET", "/", headers=nav)
        assert status == 303 and hdrs["Set-Cookie"].startswith("pwos_session=")
        for bad in ({**nav, "Sec-Fetch-Site": "cross-site"}, {**nav, "Sec-Fetch-Mode": "cors"}, {**nav, "Sec-Fetch-Mode": "no-cors"}):
            status, hdrs, _ = cv._request(port, "GET", "/", headers=bad)
            assert status == 200 and "Set-Cookie" not in hdrs
    finally:
        server.stop()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_plan_keymap_selftest_and_refusals(capsys: pytest.CaptureFixture[str]) -> None:
    assert cv.main(["--config-json", str(CONFIG), "plan"]) == 0
    assert json.loads(capsys.readouterr().out)["config"]["kind"] == "pwos-cockpit-v2-config"
    assert cv.main(["--config-json", str(CONFIG), "keymap", "--platform", "linux"]) == 0
    assert json.loads(capsys.readouterr().out)["keymaps"][0]["platform"] == "linux"
    assert cv.main(["--config-json", str(CONFIG), "selftest"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["ok"] is True and len(receipt["checks"]) == 8 and receipt["ledger_verify"]["ok"] is True
    assert cv.main(["--config-json", str(CONFIG), "--set", "authority=x", "plan"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "LOCKED_KEY_OVERRIDE_REFUSED"
    assert cv.main(["plan"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "CONFIG_REQUIRED"


def test_serve_on_held_port_is_a_bind_refusal_not_a_crash(tmp_path, capsys):
    import socket

    from patchwork_os import cockpit_v2_runtime as rt

    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    try:
        port = holder.getsockname()[1]
        code = rt.main(["--config-json", str(Path(__file__).resolve().parents[1] / "config" / "cockpit_v2.example.json"),
                        "--set", f"server.state_dir={(tmp_path / 'state').as_posix()}",
                        "--set", f"server.port={port}", "serve"])
    finally:
        holder.close()
    assert code == 2
    assert json.loads(capsys.readouterr().err)["code"] == "BIND_FAILED"


# ---------------------------------------------------------------------------
# R2 regression: one configured inbox page default for the Python API and HTTP (F13).
# ---------------------------------------------------------------------------

def test_inbox_default_page_comes_from_config_and_respects_a_narrow_max(tmp_path: Path) -> None:
    narrow = cv.load_config(CONFIG, {"bus": {"inbox_page_max": 10}})
    assert cv.inbox_page_bounds(narrow["bus"]) == (10, 10)
    runtime = cv.CockpitRuntime(narrow, tmp_path / "state")
    token = runtime.bus.register_session("agent-1")
    for i in range(3):
        runtime.bus.send("agent-1", "operator", "fyi", f"note {i}")
    assert len(runtime.bus.inbox("operator")["messages"]) == 3
    assert len(runtime.bus.inbox("operator", limit=10)["messages"]) == 3
    with pytest.raises(cv.CockpitRefusal) as exc:
        runtime.bus.inbox("operator", limit=11)
    assert exc.value.code == "QUERY_INVALID"
    server, _ = cv.start_server(runtime, "127.0.0.1", 0)
    try:
        port = int(server.server_address[1])
        bearer = {"Authorization": "Bearer " + runtime.auth.token_path.read_text(encoding="utf-8").strip()}
        status, _, raw = cv._request(port, "GET", "/api/bus/inbox", headers=bearer)
        assert status == 200 and len(json.loads(raw)["messages"]) == 3
        assert cv._request(port, "GET", "/api/bus/inbox?limit=10", headers=bearer)[0] == 200
        assert cv._request(port, "GET", "/api/bus/inbox?limit=11", headers=bearer)[0] == 400
        agent = {"X-PWOS-Bus-Token": token, "Sec-Fetch-Site": "none"}
        assert cv._request(port, "GET", "/api/bus/inbox", headers=agent)[0] == 200
    finally:
        server.stop()

    small = cv.load_config(CONFIG, {"bus": {"inbox_page_default": 2}})
    box = cv.Mailbox(HashChainLedger(tmp_path / "small.jsonl"), small["bus"], clock=Clock())
    box.register_session("agent-1")
    for i in range(3):
        box.send("agent-1", "operator", "fyi", f"note {i}")
    page = box.inbox("operator")
    assert [m["seq"] for m in page["messages"]] == [1, 2] and page["has_more"] is True


@pytest.mark.parametrize("layer,code", [
    ({"bus": {"inbox_page_default": 0}}, "BUS_PAGE_INVALID"),
    ({"bus": {"inbox_page_default": "20"}}, "BUS_PAGE_INVALID"),
    ({"bus": {"inbox_page_max": True}}, "BUS_PAGE_INVALID"),
    ({"server": {"port": 70000}}, "PORT_INVALID"),
    ({"server": {"port": "8080"}}, "PORT_INVALID"),
    ({"server": {"state_dir": " "}}, "STATE_DIR_INVALID"),
])
def test_config_refuses_invalid_page_port_and_state_dir_before_any_write(tmp_path: Path, layer, code) -> None:
    with pytest.raises(cv.CockpitRefusal) as exc:
        cv.load_config(CONFIG, layer)
    assert exc.value.code == code
