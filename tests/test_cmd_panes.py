# SPDX-License-Identifier: Apache-2.0
"""Live pipe and PTY tests for the command console."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from patchwork_os import _cmd_panes as panes


@pytest.fixture
def manager(tmp_path):
    limits = {
        "max_panes": 2, "max_scrollback_bytes": 16, "ring_records": 8,
        "grant_seconds": 60, "max_key_bytes": 32, "chunk_bytes": 1,
        "cols": [10, 300], "rows": [2, 120], "request_seconds": 1,
        "shutdown_seconds": 2, "closed_panes": 1,
    }
    config = {"profiles": ["echo-worker", "pty-echo"], "limits": limits}
    with panes.TerminalPaneManager("test", config=config, state_dir=tmp_path) as manager:
        yield manager
    assert manager.orphan_count == 0


def grant(manager, pane, page="first"):
    granted = manager.act(pane["id"], "control",
                          {"action": "grant", "birth": pane["birth"]}, page)
    assert not granted["read_only"] and granted["next_seq"] == 1
    assert len(granted["receipt_sha256"]) == 64
    return {"birth": pane["birth"], "lease": granted["lease"], "seq": 1}


def read_until(manager, pane, needle):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        data = manager.output(pane["id"], pane["birth"])
        if needle in "".join(row["text"] for row in data["events"]):
            return data
        time.sleep(0.01)
    pytest.fail("expected echo unavailable")


def test_exec_is_fixed_and_reaped(manager, monkeypatch):
    for name in ["AUTH", "PWOS_OTHER", "SESSION_COOKIE", "API_TOKEN", "SECRET", "PYTHONPATH"]:
        monkeypatch.setenv(name, "must not inherit")
    children = []
    popen = subprocess.Popen

    def record(argv, **options):
        assert argv[:4] == [sys.executable, "-X", "utf8", "-B"]
        assert "-I" in argv and "-S" in argv
        assert Path(argv[-1]) == Path(panes.__file__).with_name("_echo_worker.py")
        assert not options["shell"] and options["close_fds"]
        assert Path(options["cwd"]).parent == manager._state_dir
        assert not (Path(options["cwd"]) / "api.token").exists()
        assert set(options["env"]) <= {"SystemRoot"}
        assert options["env"] != os.environ
        if os.name == "nt":
            assert options["creationflags"] & subprocess.CREATE_NO_WINDOW
        else:
            assert options["start_new_session"]
        children.append(popen(argv, **options))
        return children[-1]

    monkeypatch.setattr(subprocess, "Popen", record)
    for profile in ("unknown", "echo-worker extra", "sh", {"argv": []}):
        with pytest.raises(panes.CmdError) as exc:
            manager.launch(profile)
        assert exc.value.status == 403
    assert not children
    pane = manager.launch("echo-worker")
    assert pane["read_only"] and pane["owned"] and "pid" not in pane
    assert children[0].poll() is None and manager.launched_count == 1
    assert manager.orphan_count == 1
    assert manager.safe_shutdown()
    assert children[0].returncode is not None
    assert children[0].stdin.closed and children[0].stdout.closed
    assert not manager._work_dir.exists()
    assert not manager.orphan_count
    with pytest.raises(panes.CmdError):
        manager.launch("echo-worker")
    assert len(children) == 1


def test_guard_matrix_makes_no_adapter_calls(manager, monkeypatch):
    one = manager.launch("echo-worker")
    two = manager.launch("echo-worker")
    calls = []
    with monkeypatch.context() as patch:
        for method in ("write", "resize", "close"):
            patch.setattr(panes._EchoProcess, method, lambda *args: calls.append(args))

        def deny(fields, page="first", status=423):
            for action, extra in (("keys", {"text": "hello"}),
                                  ("resize", {"cols": 100, "rows": 30}), ("close", {})):
                with pytest.raises(panes.CmdError) as exc:
                    manager.act(one["id"], action, fields | extra, page)
                assert exc.value.status == status
                if status == 423:
                    assert exc.value.code == "READ_ONLY"

        deny({"birth": one["birth"]})
        fields = grant(manager, one)
        deny(fields, page="second")
        deny(fields | {"birth": two["birth"]}, status=409)
        deny(fields | {"lease": grant(manager, two)["lease"]})
        deny(fields | {"seq": 2}, status=409)
        deny(fields | {"seq": True}, status=400)
        deny(fields | {"id": two["id"]}, status=400)
        revoke = {"action": "revoke", "lease": fields["lease"], "birth": one["birth"]}
        with pytest.raises(panes.CmdError):
            manager.act(one["id"], "control", revoke, "second")
        assert manager.act(one["id"], "control", revoke, "first")["read_only"]
        deny(fields)
        new = grant(manager, one)
        deny(fields)
        manager.revoke_page("first")
        deny(new)
        new = grant(manager, one)
        patch.setattr(panes, "monotonic", lambda: time.monotonic() + 61)
        deny(new)
        assert not calls


def test_capacity_and_grant_have_one_winner(manager):
    pane = manager.launch("echo-worker")

    def attempt(page):
        try:
            manager.launch("echo-worker")
            launched = 201
        except panes.CmdError as error:
            launched = error.status
        try:
            grant(manager, pane, page)
            granted = 200
        except panes.CmdError as error:
            granted = error.status
        return launched, granted

    with ThreadPoolExecutor(2) as pool:
        launches, grants = zip(*pool.map(attempt, ("one", "two")))
    assert sorted(launches) == [201, 429]
    assert sorted(grants) == [200, 423]
    assert len(manager.panes("one")) == 2
    assert manager.panes("one")[0]["read_only"] != manager.panes("two")[0]["read_only"]


@pytest.mark.parametrize("profile", ["echo-worker", "pty-echo"])
def test_literal_utf8_resize_replay_and_close(manager, profile):
    if os.name != "posix" and profile == "pty-echo":
        with pytest.raises(panes.CmdError) as exc:
            manager.launch(profile)
        assert exc.value.status == 503
        return
    pane = manager.launch(profile)
    pid = pane["id"]
    fields = grant(manager, pane)
    for text in ("", "\x00", "\x1b[c", "\x07", "\x9b", "x" * 33, "\ud800", 1):
        with pytest.raises(panes.CmdError) as exc:
            manager.act(pid, "keys", fields | {"text": text}, "first")
        assert exc.value.status == 400
    text = "$(x)\u03a9\r"
    ack = manager.act(pid, "keys", fields | {"text": text}, "first")
    assert ack == {"accepted_bytes": len(text.encode()), "next_seq": 2}
    with pytest.raises(panes.CmdError) as exc:
        manager.act(pid, "keys", fields | {"text": "replayed"}, "first")
    assert exc.value.status == 409
    data = read_until(manager, pane, text)
    assert "".join(row["text"] for row in data["events"]) == text
    assert manager.output(pid, pane["birth"], data["next"])["events"] == []
    fields["seq"] = 2
    for cols in (True, 1, 999, 32.0):
        with pytest.raises(panes.CmdError) as exc:
            manager.act(pid, "resize", fields | {"cols": cols, "rows": 30}, "first")
        assert exc.value.status == 400
    result = manager.act(pid, "resize", fields | {"cols": 100, "rows": 30}, "first")
    assert result == {"cols": 100, "rows": 30, "next_seq": 3, "virtual": profile == "echo-worker"}
    if profile == "pty-echo":
        import termios
        assert termios.tcgetwinsize(manager._active[pid].adapter.master) == (30, 100)
    assert manager.act(pid, "close", fields | {"seq": 3}, "first")["closed"]
    result = manager.output(pid, pane["birth"], data["next"])
    assert result["closed"] and result["events"][-1]["kind"] == "closed"
    assert manager.orphan_count == 0 and not manager.panes("first")


def test_bounded_replay_resets_and_retires_closed_panes(manager):
    for index in range(2):
        pane = manager.launch("echo-worker")
        pid = pane["id"]
        fields = grant(manager, pane)
        manager.act(pid, "keys", fields | {"text": "\u20ac" * 10 + "!"}, "first")
        data = read_until(manager, pane, "!")
        events = data["events"]
        assert events[0]["kind"] == "reset" and events[0]["seq"] > 0
        assert events[-1]["kind"] == "output"
        assert [row["seq"] for row in events] == list(range(events[0]["seq"], data["next"] + 1))
        assert sum(len(row["text"].encode()) for row in events) <= 16
        assert len(events) <= 9
        events[-1]["text"] = "tainted"
        assert manager.output(pid, pane["birth"])["events"][-1]["text"] == "!"
        with pytest.raises(panes.CmdError):
            manager.output(pid, pane["birth"], data["next"] + 1)
        with pytest.raises(panes.CmdError):
            manager.output(pid, "wrong")
        manager.act(pid, "close", fields | {"seq": 2}, "first")
        if index == 0:
            first = pane
    with pytest.raises(panes.CmdError) as exc:
        manager.output(first["id"], first["birth"])
    assert exc.value.status == 404


def test_failed_launch_and_partial_write(manager, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("no adapter")

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", unavailable)
        with pytest.raises(panes.CmdError) as exc:
            manager.launch("echo-worker")
        assert exc.value.status == 503
        assert manager.launched_count == manager.orphan_count == 0
    pane = manager.launch("echo-worker")
    fields = grant(manager, pane)
    calls = []

    def partial(adapter, data):
        calls.append(data)
        return 1

    monkeypatch.setattr(panes._EchoProcess, "write", partial)
    with pytest.raises(panes.CmdError) as exc:
        manager.act(pane["id"], "keys", fields | {"text": "sample"}, "first")
    assert exc.value.code == "DELIVERY_UNCERTAIN"
    with pytest.raises(panes.CmdError):
        manager.act(pane["id"], "keys", fields | {"text": "sample"}, "first")
    assert calls == [b"sample"]


def test_uninitialized_manager_cannot_create_children(manager, tmp_path):
    new_manager = panes.TerminalPaneManager(config=manager.config, state_dir=tmp_path)
    try:
        # Resources may already exist while the lifecycle is not yet ready.
        new_manager.initialize()
        with pytest.raises(panes.CmdError):
            new_manager.launch("echo-worker")
    finally:
        new_manager.shutdown()
        new_manager.safe_shutdown()


def test_write_rechecks_expiry_before_dispatch(manager, monkeypatch):
    import threading

    pane = manager.launch("echo-worker")
    fields = grant(manager, pane)
    caller = threading.current_thread()
    writes = []
    monkeypatch.setattr(panes, "monotonic",
                        lambda: time.monotonic() + (0 if threading.current_thread() is caller else 61))
    monkeypatch.setattr(panes._EchoProcess, "write", lambda adapter, data: writes.append(data))
    with pytest.raises(panes.CmdError) as exc:
        manager.act(pane["id"], "keys", fields | {"text": "stale"}, "first")
    assert exc.value.status == 423 and not writes


def test_shutdown_joins_before_releasing_descriptors(manager, monkeypatch):
    import threading

    entered = threading.Event()
    finished = threading.Event()
    original = panes._EchoProcess.read

    def read(adapter, count):
        entered.set()
        try:
            return original(adapter, count)
        finally:
            # Let the shutdown thread proceed while the reader still owns the fd.
            time.sleep(0.02)
            if not adapter.child.stdout.closed:
                finished.set()

    monkeypatch.setattr(panes._EchoProcess, "read", read)
    manager.launch("echo-worker")
    assert entered.wait(2)
    assert manager.safe_shutdown()
    assert finished.is_set()


def test_unexpected_exit_reaps_and_releases_slot(manager):
    pane = manager.launch("echo-worker")
    child = manager._active[pane["id"]].adapter.child
    fields = grant(manager, pane)
    manager.launch("echo-worker")
    child.kill()
    deadline = time.monotonic() + 4
    while not manager.output(pane["id"], pane["birth"])["closed"]:
        if time.monotonic() > deadline:
            pytest.fail("worker exit was not observed")
        time.sleep(0.01)
    replacement = manager.launch("echo-worker")
    assert child.returncode is not None
    assert replacement["read_only"] and replacement["birth"] != pane["birth"]
    with pytest.raises(panes.CmdError) as exc:
        manager.act(replacement["id"], "keys", fields | {"text": "old"}, "first")
    assert exc.value.status in (409, 423)


def test_stalled_write_stops_worker_before_retry(manager, monkeypatch):
    pane = manager.launch("echo-worker")

    def blocked_write(adapter, data):
        adapter.child.wait(timeout=5)
        return 0

    fields = grant(manager, pane)
    monkeypatch.setattr(panes._EchoProcess, "write", blocked_write)
    with pytest.raises(panes.CmdError) as exc:
        manager.act(pane["id"], "keys", fields | {"text": "stalled"}, "first")
    assert exc.value.code == "DELIVERY_UNCERTAIN"
    assert manager.orphan_count == 0 and not manager.panes("first")


def test_windows_launch_arguments_without_platform_dependencies(tmp_path, monkeypatch):
    """Exercise argument selection only. Native process and job tests need Windows."""
    from types import SimpleNamespace

    windowless = 0x08000000
    monkeypatch.setattr(panes, "os", SimpleNamespace(
        name="nt", environ={"SystemRoot": "system", "SECRET": "unavailable"}))
    monkeypatch.setattr(panes.subprocess, "CREATE_NO_WINDOW", windowless, raising=False)

    def check_call(argv, **options):
        assert options["env"] == {"SystemRoot": "system"}
        assert options["creationflags"] == windowless
        assert not options["start_new_session"]
        raise OSError("stop at process boundary")

    monkeypatch.setattr(panes.subprocess, "Popen", check_call)
    with pytest.raises(OSError, match="stop at process boundary"):
        panes._EchoProcess("echo-worker", tmp_path, 1, 80, 24)
    with pytest.raises(panes.CmdError) as exc:
        panes._EchoProcess("pty-echo", tmp_path, 1, 80, 24)
    assert exc.value.code == "PTY_UNAVAILABLE"


def test_late_replay_keeps_history_only(manager):
    import gc
    import weakref

    pane = manager.launch("echo-worker")
    child = weakref.ref(manager._active[pane["id"]].adapter.child)
    fields = grant(manager, pane)
    manager.act(pane["id"], "close", fields, "first")
    gc.collect()
    assert child() is None
    assert manager.output(pane["id"], pane["birth"])["closed"]
