# SPDX-License-Identifier: Apache-2.0
"""Behavioral controls for the in-process engine and explicit handoffs."""

import gc
import io
import json
import logging
import os
import subprocess
import sys
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, dataclass, replace
from pathlib import Path

import pytest

from patchwork_os import class_flow as flow

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("encoding", ["cp949", "cp1252", "ascii"])
@pytest.mark.parametrize("unicode_symbols", [False, True])
def test_depth_encoding_and_isolation(encoding, unicode_symbols, tmp_path):
    output = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
    log = tmp_path / "one.log"
    second = tmp_path / "two.log"
    events = tmp_path / "trace.jsonl"
    before = set(logging.Logger.manager.loggerDict)
    sync = threading.Barrier(2, timeout=3)
    with flow.LoggableBase("same", stream=output, unicode_symbols=unicode_symbols,
                           log_file=log, jsonl_path=events) as a:
        with flow.LoggableBase("same", level=flow.LogLevel.ERROR, log_file=second) as b:
            assert a.logger is not b.logger
            b.log_info("hidden")
            b.log_error("other")
            a.log_info("line\r\n\x1b\U0001f310")
            assert b.depth == 0

            def write(depth):
                with pytest.raises(RuntimeError), a.span("scope"):
                    if depth == 2:
                        a.push_depth()
                    sync.wait()
                    assert a.depth == depth
                    a.log_event("step.start")
                    raise RuntimeError()
                return a.depth

            with ThreadPoolExecutor(max_workers=2) as pool:
                assert list(pool.map(write, [1, 2])) == [0, 0]
            assert a.depth == a.pop_depth() == 0
            assert len(a._compact_depth_arrow(10**6)) < 50
        assert not b.logger.handlers
        assert not output.closed
    a.close_logging()
    assert not a.logger.handlers
    assert set(logging.Logger.manager.loggerDict) == before
    assert len(log.read_text(encoding="utf-8").splitlines()) == 3
    assert len(output.buffer.getvalue().decode(encoding).splitlines()) == 3
    assert "other" in second.read_text() and "hidden" not in second.read_text()
    assert "other" not in log.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in events.read_bytes().splitlines()]
    assert [r["seq"] for r in rows] == [1, 2, 3]
    assert sorted(r["call_depth"] for r in rows) == [0, 1, 2]
    assert all(r["schema"] == "pwos-class-flow-telemetry-v1" and
               r["trace_id"] == a.trace_id and r["run_id"] == a.run_id for r in rows)
    assert flow.LogSymbols().for_level(flow.LogLevel.INFO) == "[INF]"
    events.rename(tmp_path / "released")


def test_borrowed_logging_and_final_release(tmp_path):
    path = tmp_path / "events"
    registry = flow.ComponentRegistry()
    a, b = (flow.FlowComponentBase(k, registry=registry, jsonl_path=path) for k in ("a", "b"))
    mixin = flow.LoggingMixin()
    mixin.bind_logging(a)
    mixin.log(flow.LogLevel.INFO, "once")
    mixin.close_logging()
    a.log_info("twice")
    handler, = a.logger.handlers
    a.close_logging()
    b.log_info("third")
    b.close_logging()
    assert handler.stream is None
    assert [json.loads(row)["seq"] for row in path.read_bytes().splitlines()] == [1, 2, 3]


def test_lifecycle_scopes_and_duplicate_refusal():
    left, right = flow.ComponentRegistry(), flow.ComponentRegistry()
    with flow.FlowComponentBase("item", registry=left) as first:
        with flow.FlowComponentBase("item", registry=right) as second:
            assert first.safe_initialize() and second.ready
            assert left.status_all()["item"]["ready"]
            duplicate = flow.FlowComponentBase("item", registry=left)
            assert not duplicate.safe_initialize()
            assert not left.unregister("item", duplicate)
            assert left.get("item") is first
            assert left.list_components() == ["item"]
        assert right.get("item") is None
        assert left.shutdown_all()
    uptime = first.uptime_seconds
    assert uptime > 0 and first.safe_shutdown() and not first.safe_initialize()
    assert first.uptime_seconds == uptime
    ref = weakref.ref(first)
    del first
    gc.collect()
    assert ref() is None


def test_rollback_concurrent_start_and_secondary_cleanup():
    events = []
    registry = flow.ComponentRegistry()

    class Example(flow.FlowComponentBase):
        def initialize(self):
            assert not self.safe_initialize()
            assert registry.get(self.name) is None
            events.append("start")
            self.add_cleanup(events.append, "last")
            self.add_cleanup(events.append, "first")
            if self.name == "bad":
                raise ValueError("private")

        def shutdown(self):
            events.append("stop")
            raise ValueError("private")

    bad = Example("bad", registry=registry)
    with pytest.raises(RuntimeError):
        with bad:
            pytest.fail("failed start entered body")
    assert events == ["start", "first", "last"]
    assert not registry.status_all() and not bad.ready and not bad.uptime_seconds
    assert "private" not in json.dumps(bad.status_report())
    service = Example("good", registry=registry)
    with ThreadPoolExecutor(4) as pool:
        assert all(pool.map(lambda _: service.safe_initialize(), range(4)))
    with pytest.raises(LookupError) as exc:
        with service:
            raise LookupError()
    assert "shutdown" in exc.value.__notes__[0]
    assert not service.safe_shutdown()
    assert events[3:] == ["start", "stop", "first", "last"]
    assert not registry.status_all()


def test_config_schema_and_immutable_layers():
    base = dict(schema_version=1, kind="example", limits={"size": 5}, count=2,
                security_locked_keys=["limits.size"])
    with flow.FlowComponentBase.from_layers("x", config_json=base, input_json={"count": 3},
                                            set_pairs=["count=4"]) as service:
        assert service.config["count"] == 4 and base["count"] == 2
        with pytest.raises(TypeError):
            service.config["limits"]["size"] = 1
        assert "count=4" not in json.dumps(service.status_report())
    for layer in ({"extra": 1}, {"limits": {"new": 1}}, {"limits": None},
                  {"limits": {"size": 0}}):
        with pytest.raises(ValueError):
            flow.FlowComponentBase.from_layers("x", config_json=base, input_json=layer)
    with pytest.raises(ValueError):
        flow.FlowComponentBase.from_layers("x", config_json={**base, "schema_version": True})


@dataclass(frozen=True)
class Note:
    title: str


def test_actor_bindings_identity_and_read_journal():
    context = flow.FlowContext(max_reads=3)
    a, b, c = (context.for_actor(n) for n in "abc")
    note = Note("Index")
    a.put_obj("draft", note)
    b.put_obj("copy", note)
    assert b.get_obj("draft", Note) is b.require_obj("draft", Note) is note
    assert c.require_obj("draft", Note) is note
    assert b.get_obj("absent", default=note) is note
    with pytest.raises(TypeError):
        b.get_obj("draft", int)
    with pytest.raises(KeyError):
        c.require_obj("absent", int)
    with pytest.raises(ValueError):
        c.put_obj("draft", "replacement")
    with pytest.raises(ValueError):
        c.put_obj("forged", note, producer="a")
    with pytest.raises(OverflowError):
        c.get_obj("draft")
    draft, copy = context.lineage()
    assert (draft.key, draft.type_name, draft.producer, draft.consumers, draft.version) == (
        "draft", "Note", "a", ("b", "b", "c"), 1)
    assert copy.consumers == () and copy.producer == "b"
    with pytest.raises(FrozenInstanceError):
        copy.key = "other"
    assert [entry["read_index"] for entry in context.reads()] == [1, 2, 3]
    context.reads()[0]["key"] = "other"
    assert context.reads()[0]["key"] == "draft"
    assert context.elapsed_seconds >= 0


def test_envelope_vector_and_process_boundary(tmp_path):
    ctx = flow.FlowContext(run_id="run-1", trace_id="trace-1", artifact_dir=tmp_path)
    ctx.put_obj("draft", Note("Index"), producer="load")
    with pytest.raises(TypeError):
        ctx.export_envelope("draft")
    ctx.register_codec(Note, "note.v1", vars, lambda doc: Note(**doc))
    envelope = ctx.cross_process_envelope("draft")
    digest = "b4dc3e4425fcd4c9830fc12c68700d87886d5fe814a876375c2dd053f271f84b"
    assert envelope.sha256 == digest and envelope.size_bytes == 136
    assert flow.verify_envelope(envelope, expected_digest=digest)
    encoded = (tmp_path / digest).read_bytes()
    assert len(encoded) == 136 and not encoded.endswith(b"\n")
    script = """from patchwork_os.class_flow import FlowContext, CrossProcessEnvelope
from dataclasses import dataclass
import json, sys
@dataclass
class Note:
    title: str
ctx = FlowContext(artifact_dir=sys.argv[1])
ctx.register_codec(Note, 'note.v1', vars, lambda doc: Note(**doc))
env = CrossProcessEnvelope(**json.load(sys.stdin))
ctx.import_envelope(env, expected_digest=sys.argv[2])
print(ctx.require_obj('draft', Note).title)
"""
    from dataclasses import asdict
    proc = run_python("-c", script, str(tmp_path), digest, data=json.dumps(asdict(envelope)))
    assert proc.stdout.strip() == "Index"
    dst = flow.FlowContext(artifact_dir=tmp_path)
    with pytest.raises(ValueError):
        dst.import_envelope(envelope, expected_digest=digest)
    dst.register_codec(Note, "note.v1", vars, lambda doc: Note(**doc))
    for delta in ({"producer": "other"}, {"sha256": "0"*64}, {"size_bytes": 0},
                  {"schema_version": True}, {"payload": {"title": "Edits"}}):
        with pytest.raises(ValueError):
            dst.import_envelope(replace(envelope, **delta), expected_digest=digest)
    path = tmp_path / digest
    path.write_bytes(encoded.replace(b"Index", b"Other"))
    with pytest.raises(ValueError, match="artifact integrity mismatch"):
        ctx.cross_process_envelope("draft")
    with pytest.raises(ValueError):
        dst.import_envelope(envelope, expected_digest=digest)
    assert not dst.lineage()
    path.write_bytes(encoded)
    dst.import_envelope(envelope, expected_digest=digest)
    assert dst.require_obj("draft", Note) == Note("Index")


def test_exported_envelope_rejects_invalid_json_and_provenance():
    context = flow.FlowContext()
    context.put_obj("n", Note("Item"), producer="owner")
    context.for_actor("viewer").require_obj("n", Note)
    env = context.export_envelope("n", serializer=vars)
    assert env.consumers == ("viewer",) and context.verify_envelope(env)
    with pytest.raises(ValueError):
        context.verify_envelope(replace(env, consumers=()))
    with pytest.raises(ValueError):
        context.verify_envelope(env, expected_digest="1"*64)
    for bad in (float("nan"), {1: "non-string"}):
        with pytest.raises((ValueError, TypeError)):
            context.export_envelope("n", serializer=lambda _: bad)


def test_shared_state_copy_ownership_and_restore():
    state = flow.SharedStateStore(capacities={"events": 2})
    obj = {"nested": [0]}
    assert state.set_snapshot("new", obj) == 1
    for i in range(3):
        obj["nested"][0] = i
        assert state.append_record("events", obj) == i + 2
    obj["nested"].clear()
    reader = state.read_only()
    assert not hasattr(reader, "append_record") and not hasattr(reader, "set_snapshot")
    reader.get_snapshot("new")["nested"].clear()
    reader.get_records("events")[0].clear()
    reader.to_dict()["rings"]["events"].clear()
    assert reader.get_snapshot("new") == {"nested": [0]}
    assert reader.get_records("events") == [{"nested": [1]}, {"nested": [2]}]
    with ThreadPoolExecutor(1) as pool:
        with pytest.raises(PermissionError):
            pool.submit(state.set_snapshot, "new", {}).result()
        assert pool.submit(reader.get_records, "events", 1).result() == [{"nested": [2]}]
    for value in (float("inf"), object()):
        with pytest.raises((TypeError, ValueError)):
            state.set_snapshot("bad", value)
    assert state.version == reader.version == 4
    doc = reader.to_dict()
    restored = flow.SharedStateStore.from_dict(json.loads(json.dumps(doc)))
    assert restored.to_dict() == doc
    assert restored.append_record("events", "new") == 5
    for change in ({"version": True}, {"version": -1}, {"capacities": {"events": 1}},
                   {"extra": None}):
        with pytest.raises(ValueError):
            flow.SharedStateStore.from_dict({**doc, **change})


def run_python(*args, data=None):
    return subprocess.run([sys.executable, "-X", "utf8", "-B", *args], cwd=ROOT,
                          env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                          input=data, text=True, encoding="utf-8", capture_output=True,
                          timeout=15, check=True)


def ok(_):
    return flow.StepResult.success_result()


@pytest.mark.parametrize("keep", [True, False])
def test_returned_failure_reaches_policy_and_summary(keep):
    ctx = flow.FlowContext()
    steps = []

    class Fail(flow.FlowStep):
        def on_before_execute(self, ctx):
            steps.append("before")

        def execute(self, ctx):
            ctx.put_obj("bad", "private")
            return flow.StepResult.failure_result("REFUSED")

        def on_error(self, ctx, error):
            steps.append("handled")
            raise RuntimeError("private")

        def finally_step(self, ctx):
            steps.append("cleanup")
            raise RuntimeError()

    with flow.FlowOrchestrator(continue_on_error=keep) as run:
        run.add_steps([Fail("fail"), flow.FunctionStep("free", ok)])
        run.insert_step(1, flow.FunctionStep("dep", ok, requires=("bad",)))
        run.add_step(flow.FunctionStep("unused", ok))
        assert run.remove_step("unused")
        result = run.run(ctx)
        assert result is (flow.FlowStatus.PARTIAL if keep else flow.FlowStatus.FAILED)
        assert ctx.get_obj("bad") is None
        first = ctx.get_step_result("fail")
        assert first.state == flow.StepState.FAILED and not first.success
        assert first.code == "REFUSED" and first.secondary_codes == ("ON_ERROR_FAILED", "CLEANUP_FAILED")
        assert first.published_keys == ()
        assert steps == ["before", "handled", "cleanup"]
        assert ctx.get_step_result("dep").state is (
            flow.StepState.SKIPPED if keep else flow.StepState.CANCELLED)
        assert ctx.get_step_result("free").success is keep
        assert len(run.timeline()) == 3
        assert run.get_summary()["failure_count"] == 1
        assert "private" not in run.summary_json()
        assert json.loads(run.summary_json())["status"] == result.value
        with pytest.raises(FrozenInstanceError):
            first.state = flow.StepState.SUCCEEDED
        with pytest.raises(TypeError):
            flow.StepResult(state=flow.StepState.SUCCEEDED, success=False)
        run.reset()
        assert not run.timeline() and run.state == flow.OrchestratorState.IDLE


@pytest.mark.parametrize("fail_at", [
    "should_run", "on_before_execute", "execute", "on_after_execute", "finally_step"])
def test_hooks_fail_without_publication(fail_at):
    seen = []

    class Probe(flow.FlowStep):
        def execute(self, ctx):
            ctx.put_obj("out", "hidden")
            return ok(ctx)

        def on_error(self, ctx, err):
            seen.append("error")

    def fail(*args):
        raise RuntimeError("private")

    step = Probe("probe")
    setattr(step, fail_at, fail)
    ctx = flow.FlowContext()
    with flow.FlowOrchestrator() as run:
        run.add_step(step)
        assert run.run(ctx) == flow.FlowStatus.FAILED
        assert not ctx.lineage()
        assert seen == ["error"]


def test_conditions_invalid_results_and_dependencies():
    with flow.FlowOrchestrator(continue_on_error=True) as run:
        run.add_steps([flow.ConditionalStep("skip", lambda c: False, lambda c: pytest.fail()),
                       flow.ConditionalStep("bad", lambda c: 1, ok),
                       flow.FunctionStep("invalid", lambda c: None),
                       flow.FunctionStep("dep", ok, depends_on=("bad",))])
        with pytest.raises(ValueError):
            run.add_step(flow.FunctionStep("bad", ok))
        assert run.run() == flow.FlowStatus.FAILED
        assert [e.result.state for e in run.timeline()] == [
            flow.StepState.SKIPPED, flow.StepState.FAILED,
            flow.StepState.FAILED, flow.StepState.SKIPPED]
    with flow.FlowOrchestrator() as run:
        run.add_step(flow.FunctionStep("cycle", ok, depends_on=("cycle",)))
        with pytest.raises(ValueError):
            run.run()


@pytest.mark.parametrize("collision", [False, True])
def test_concurrent_workers_publish_by_declaration(collision):
    both = threading.Barrier(2, timeout=2)
    finished = threading.Event()
    ctx = flow.FlowContext()
    note = Note("Index")
    ctx.put_obj("n", note, producer="load")

    def first(actor):
        both.wait()
        assert finished.wait(2)
        assert actor.require_obj("n", Note) is note
        assert actor.get_obj("b") is None
        actor.put_obj("a", 1)
        return ok(actor)

    def second(actor):
        both.wait()
        actor.require_obj("n", Note)
        actor.put_obj("a" if collision else "b", 2)
        finished.set()
        return ok(actor)

    with flow.ParallelFlowOrchestrator(workers=2) as run:
        run.add_parallel_group("pair", [flow.FunctionStep("one", first),
                                        flow.FunctionStep("two", second)])
        status = run.run(ctx)
        assert [r["consumer"] for r in ctx.reads()] == ["one", "two"]
        assert [entry.result.step_id for entry in run.timeline()] == ["one", "two"]
        if collision:
            assert status == flow.FlowStatus.FAILED
            assert [e.key for e in ctx.lineage()] == ["n"]
        else:
            assert status == flow.FlowStatus.SUCCEEDED
            assert [e.key for e in ctx.lineage()] == ["n", "a", "b"]


@pytest.mark.parametrize("keep", [True, False])
def test_parallel_failure_and_group_join(keep):
    context = flow.FlowContext()

    def publish(c):
        c.put_obj("good", 1)
        return ok(c)

    def fail(c):
        c.put_obj("bad", 2)
        raise RuntimeError()

    with flow.ParallelFlowOrchestrator(continue_on_error=keep) as run:
        run.add_parallel_group("work", [flow.FunctionStep("good", publish),
                                        flow.FunctionStep("bad", fail)])
        run.add_step(flow.FunctionStep("join", ok, requires=("good",)))
        assert run.run(context) == (flow.FlowStatus.PARTIAL if keep else flow.FlowStatus.FAILED)
        assert context.get_obj("good") == (1 if keep else None)
        assert context.get_obj("bad") is None
        assert context.get_step_result("join").success is keep


def test_parallel_preflight_refuses_nested_mutation():
    @dataclass(frozen=True)
    class Wrapper:
        values: list

    context = flow.FlowContext()
    context.put_obj("unsafe", Wrapper([]), producer="seed")
    with flow.ParallelFlowOrchestrator() as run:
        run.add_parallel_group("g", [flow.FunctionStep("bad", lambda c: pytest.fail())])
        with pytest.raises(TypeError):
            run.run_parallel_group("g", context)
        assert run.state == flow.OrchestratorState.FAILED


def test_stop_reentrancy_and_late_results():
    entered, release = threading.Event(), threading.Event()

    def wait(c):
        entered.set()
        assert release.wait(3)
        assert c.cancelled
        c.put_obj("late", "result")
        return ok(c)

    ctx = flow.FlowContext()
    with flow.FlowOrchestrator() as run, ThreadPoolExecutor(1) as pool:
        run.add_steps([flow.FunctionStep("wait", wait), flow.FunctionStep("pending", ok)])
        future = pool.submit(run.run, ctx)
        assert entered.wait(2)
        with pytest.raises(RuntimeError):
            run.run()
        with pytest.raises(RuntimeError):
            run.add_step(flow.FunctionStep("extra", ok))
        run.stop()
        assert not run.safe_shutdown()
        release.set()
        assert future.result(2) == flow.FlowStatus.CANCELLED
        assert not ctx.lineage()
        assert run.timeline()[1].started_ns is None


def test_interrupt_releases_run_guard():
    def interrupt(c):
        raise KeyboardInterrupt()

    with flow.FlowOrchestrator() as run:
        run.add_step(flow.FunctionStep("stop", interrupt))
        with pytest.raises(KeyboardInterrupt):
            run.run()
        assert run.state == flow.OrchestratorState.INTERRUPTED
        run.reset()
        assert run.remove_step("stop")
        assert run.run() == flow.FlowStatus.SUCCEEDED


@pytest.mark.parametrize("name", [
    "01_loggable_lifecycle", "02_typed_object_passaround_pipeline",
    "03_parallel_shared_state_engine", "04_skeleton_backend_service"])
def test_starter(name):
    proc = run_python("examples/class_flow/" + name + ".py")
    data = json.loads(proc.stdout)
    assert data["ok"] and not proc.stderr
    if name.startswith("01"):
        assert data["records"] == 3
    elif name.startswith("02"):
        assert data["count"] == 1 and ["draft", "load", "count"] in data["edges"]
        assert data["sha256"] == "b4dc3e4425fcd4c9830fc12c68700d87886d5fe814a876375c2dd053f271f84b"
    elif name.startswith("03"):
        assert data["status"] == "partial" and data["counts"] == [3, 2]
    else:
        assert data["requests"] == 2 and data["closed"]


def test_doc_snippets_share_a_clean_execution_scope():
    import re
    guide = (ROOT / "docs/architecture/python-class-flow-engine.md").read_text(encoding="utf-8")
    snippets = re.findall(r"```python\n(.*?)```", guide, re.DOTALL)
    assert len(snippets) == 5
    run_python("-c", "\n".join(snippets))


def test_telemetry_redaction_and_reentrant_format(tmp_path):
    path = tmp_path / "events"
    with flow.LoggableBase("service", jsonl_path=path) as owner:
        class Message:
            def __str__(self):
                owner.log_info("nested")
                return "outer"

        owner.log_info(Message())
        owner.log_error(RuntimeError("private token"), password="secret")
        owner.log_error("Authorization: Bearer secret")
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert [r["event_kind"] for r in rows] == ["nested", "outer", "RuntimeError", "[redacted]"]
    assert all("secret" not in str(row) and "private" not in str(row) for row in rows)


def test_artifact_refuses_link(tmp_path):
    ctx = flow.FlowContext(artifact_dir=tmp_path)
    ctx.register_codec(Note, "note.v1", vars, lambda doc: Note(**doc))
    ctx.put_obj("draft", Note("Index"), producer="load")
    env = ctx.cross_process_envelope("draft")
    path = tmp_path / env.sha256
    real = path.rename(tmp_path / "actual")
    try:
        path.symlink_to(real)
    except OSError:
        pytest.skip("local symlinks unavailable")
    with pytest.raises(ValueError):
        ctx.cross_process_envelope("draft")


def test_config_lock_and_reserved_schema_types():
    base = dict(schema_version=1, kind="example", limits={"size": 4})
    with pytest.raises(ValueError):
        flow.FlowComponentBase.from_layers("x", config_json=base, required_locks=["limits"])
    for layer in ({"schema_version": True}, {"kind": None}, {"limits": 3}):
        with pytest.raises(ValueError):
            flow.FlowComponentBase.from_layers("x", config_json=base, input_json=layer)


def test_forged_actor_and_late_read_do_not_escape_stage():
    ctx = flow.FlowContext()
    ctx.put_obj("value", 3, producer="seed")
    escaped = []

    def capture(actor):
        escaped.append(actor)
        with pytest.raises(AttributeError):
            actor.name = "fake"
        actor.put_obj("good", actor.require_obj("value", int))
        return ok(actor)

    with flow.FlowOrchestrator() as run:
        run.add_step(flow.FunctionStep("step", capture))
        assert run.run(ctx) == flow.FlowStatus.SUCCEEDED
    with pytest.raises(RuntimeError):
        escaped[0].get_obj("value")
    assert ctx.lineage()[1].producer == "step"
    assert ctx.lineage()[0].consumers == ("step",)


def test_step_failure_preserves_actual_reads_even_on_interrupt():
    ctx = flow.FlowContext()
    ctx.put_obj("value", 1, producer="seed")

    def stop(actor):
        actor.require_obj("value", int)
        actor.put_obj("out", 2)
        raise KeyboardInterrupt()

    with flow.FlowOrchestrator() as run:
        run.add_steps([flow.FunctionStep("halt", stop), flow.FunctionStep("later", ok)])
        with pytest.raises(KeyboardInterrupt):
            run.run(ctx)
        assert ctx.lineage()[0].consumers == ("halt",)
        assert ctx.get_obj("out") is None
        assert [entry.result.state for entry in run.timeline()] == [
            flow.StepState.CANCELLED, flow.StepState.CANCELLED]


def test_state_mutation_caps():
    store = flow.SharedStateStore(2, max_keys=1, max_value_bytes=8)
    with pytest.raises(ValueError):
        store.append_record("first", "oversize")
    assert store.append_record("second", False) == 1
    with pytest.raises(OverflowError):
        store.set_snapshot("first", 0)
    assert store.version == 1
    with pytest.raises(ValueError):
        flow.SharedStateStore.from_dict({**store.to_dict(), "capacities": {"second": True}})


@pytest.mark.parametrize("parallel", [False, True])
def test_registry_shutdown_defers_until_active_step_exits(parallel):
    entered, release = threading.Event(), threading.Event()
    registry = flow.ComponentRegistry()
    events = []

    class Blocking(flow.FlowStep):
        def execute(self, actor):
            events.append("enter")
            entered.set()
            assert release.wait(3)
            assert self.ready and actor.cancelled
            events.append("return")
            return ok(actor)

        def finally_step(self, actor):
            events.append("finally")

        def shutdown(self):
            events.append("shutdown")

    step = Blocking("worker", registry=registry)
    run = flow.ParallelFlowOrchestrator("flow", registry=registry)
    if parallel:
        run.add_parallel_group("pair", [step, flow.FunctionStep("peer", ok)])
    else:
        run.add_step(step)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(run.run)
        try:
            assert entered.wait(2)
            assert not registry.shutdown_all()
            assert not registry.shutdown_all()
            assert events == ["enter"]
            assert registry.get("worker") is step
        finally:
            release.set()
        assert future.result(2) == flow.FlowStatus.CANCELLED
    assert not registry.status_all()
    assert run.safe_shutdown() and step.safe_shutdown()
    assert events == ["enter", "return", "finally", "shutdown"]


def test_cancelled_plan_closes_owned_files_and_preserves_borrowed_steps(tmp_path):
    later = flow.FunctionStep("later", ok, jsonl_path=tmp_path / "later")
    handler, = later.logger.handlers
    with flow.FunctionStep("borrowed", ok, jsonl_path=tmp_path / "borrowed") as borrowed:
        with flow.FlowOrchestrator() as run:
            run.add_steps([borrowed,
                           flow.FunctionStep("fail", lambda _: flow.StepResult.failure_result()),
                           later])
            assert run.run() == flow.FlowStatus.FAILED
            assert run.timeline()[-1].result.code == "NOT_STARTED"
        assert handler.stream is None and not later.logger.handlers
        assert borrowed.ready and borrowed.logger.handlers
        (tmp_path / "later").unlink()


@pytest.mark.parametrize("parallel", [False, True])
def test_interrupt_timestamps_distinguish_started_from_pending(parallel):
    ctx = flow.FlowContext()
    ctx.put_obj("seed", 1, producer="load")
    ready = threading.Barrier(2, timeout=2)

    def consume(actor):
        actor.require_obj("seed", int)
        if parallel:
            ready.wait()
        raise KeyboardInterrupt()

    def peer(actor):
        actor.require_obj("seed", int)
        ready.wait()
        actor.put_obj("unpublished", 1)
        return ok(actor)

    with flow.ParallelFlowOrchestrator() as run:
        active = flow.FunctionStep("active", consume)
        if parallel:
            run.add_parallel_group("pair", [active, flow.FunctionStep("peer", peer)])
        else:
            run.add_step(active)
        run.add_step(flow.FunctionStep("pending", ok))
        with pytest.raises(KeyboardInterrupt):
            run.run(ctx)
        first, *peers, last = run.timeline()
        assert first.result.code == "INTERRUPTED"
        assert first.started_ns is not None and first.finished_ns >= first.started_ns
        assert first.result.duration_ns == first.finished_ns - first.started_ns
        assert last.result.code == "NOT_STARTED"
        assert last.started_ns is last.finished_ns is None
        assert ctx.get_step_result("active") == first.result
        if parallel:
            assert peers[0].result.success and not peers[0].result.published_keys
            assert peers[0].started_ns is not None and peers[0].finished_ns is not None
            assert ctx.get_obj("unpublished") is None
        assert ctx.lineage()[0].consumers == (("active", "peer") if parallel else ("active",))


@pytest.mark.parametrize("started", [False, True])
def test_removing_step_transfers_ownership_to_next_plan(tmp_path, started):
    events = []

    class Moving(flow.FlowStep):
        def initialize(self):
            events.append("start")

        def execute(self, actor):
            events.append("execute")
            return ok(actor)

        def shutdown(self):
            events.append("shutdown")

    moving = Moving("moving", jsonl_path=tmp_path / "moving")
    handler, = moving.logger.handlers
    with flow.FlowOrchestrator("destination") as destination:
        with flow.ParallelFlowOrchestrator("source") as source:
            source.add_parallel_group("pair", [moving, flow.FunctionStep("other", ok)])
            if started:
                assert source.run() == flow.FlowStatus.SUCCEEDED
            detached = source.remove_step("moving")
            assert detached is moving and source.remove_step("moving") is None
            destination.add_step(detached)
        assert handler.stream is not None
        assert destination.run() == flow.FlowStatus.SUCCEEDED
        assert moving.ready
    assert handler.stream is None
    assert events == ["start"] + ["execute"] * (1 + started) + ["shutdown"]


@pytest.mark.parametrize("started", [False, True])
def test_removed_step_is_released_by_old_plan(tmp_path, started):
    with flow.FlowOrchestrator("source") as source:
        original = flow.FunctionStep("item", ok, log_file=tmp_path / "item")
        source.add_step(original)
        if started:
            assert source.run() == flow.FlowStatus.SUCCEEDED
        ref = weakref.ref(original)
        assert source.remove_step("item")
        assert original.safe_shutdown()
        del original
        gc.collect()
        assert ref() is None
        assert source.run() == flow.FlowStatus.SUCCEEDED


def test_removing_externally_owned_step_keeps_borrowing():
    with flow.FunctionStep("borrowed", ok) as step:
        with flow.FlowOrchestrator() as owner:
            owner.add_step(step)
            assert owner.run() == flow.FlowStatus.SUCCEEDED
            assert owner.remove_step(step.name)
        with flow.FlowOrchestrator() as other:
            other.add_step(step)
            assert other.run() == flow.FlowStatus.SUCCEEDED
        assert step.ready
