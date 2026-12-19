<!-- SPDX-License-Identifier: Apache-2.0 -->
# Python class flow engine

Use `patchwork_os.class_flow` when several stages need to share a typed
object, describe who used it and shut down cleanly. Everything in the engine
runs in the Python 3.11+ standard library. Importing it opens no files and
starts no workers. Each application owns its registry, runs and state.

## Start with a working example

From a checkout with the project installed in the active environment, run

```sh
python -X utf8 -B examples/class_flow/01_loggable_lifecycle.py
python -X utf8 -B examples/class_flow/02_typed_object_passaround_pipeline.py
python -X utf8 -B examples/class_flow/03_parallel_shared_state_engine.py
python -X utf8 -B examples/class_flow/04_skeleton_backend_service.py
```

For an uninstalled checkout, set `PYTHONPATH` to the absolute path of
`src` for these commands. Every starter prints one JSON result. Each exits
on its own, including the HTTP server. A failed check exits nonzero.

| Starter | Check it performs | Change to try |
|---|---|---|
| [Lifecycle](../../examples/class_flow/01_loggable_lifecycle.py) | Three JSON lines, depths 0, 1, 0 and an immediate rename | Raise after acquiring a resource and inspect the cleanup |
| [Pipeline](../../examples/class_flow/02_typed_object_passaround_pipeline.py) | The original note survives local reads and a second run reconstructs an equal copy | Add a second word and adjust the condition and expected digest |
| [Parallel readers](../../examples/class_flow/03_parallel_shared_state_engine.py) | A failed optional reader still allows a join with counts 3 and 2 | Turn off continuation and observe the missing output |
| [HTTP reader](../../examples/class_flow/04_skeleton_backend_service.py) | Two real requests and a closed ephemeral listener | Replace the synthetic link with a public domain record |

The HTTP starter serves public synthetic fixtures only. For private data,
follow the [console bring-up procedure](../bringup/pwos-cmd-bringup.md).
Its authenticated endpoints, path checks, leases and process ownership are
application responsibilities.

## Choose how to pass data

| Use | Owner | Read behavior |
|---|---|---|
| Tier A, local object | `FlowContext` per run | Same identity, type checked, one read witness per lookup |
| Tier B, live updates | A coordinator with a `SharedStateStore` | Detached snapshots and bounded records for concurrent readers |
| Tier C, explicit handoff | A private artifact directory and registered codecs | An independently verified document decoded into a new instance |

A typical pipeline uses all three. The loader creates a frozen dataclass,
the analysis stage reads that exact instance and the coordinator publishes
a compact report. Send another process a verified artifact only when it
needs a durable copy. Keep live connections, locks and callbacks local.

## Components and resource ownership

Give one `ComponentRegistry()` to a set of cooperating components. A default
component creates a private registry. Reusing a name in another runtime is
safe. Within one registry, initialization reserves the name before calling
the component hook. Only ready components appear in `get(name)`,
`list_components()`, `snapshot()` and `status_all()`. A duplicate cannot
unregister the original. To release an explicit registration, use
`unregister(name, instance)` with the object that owns the name.

```python
from patchwork_os.class_flow import ComponentRegistry, FlowComponentBase

class Catalog(FlowComponentBase):
    def initialize(self):
        self.rows = []
        self.add_cleanup(self.rows.clear)

    def shutdown(self):
        self.log_event("catalog.stop", count=len(self.rows))

runtime = ComponentRegistry()
with Catalog("catalog", registry=runtime, config={"batch": 8}) as service:
    service.rows.append("one")
    assert runtime.get("catalog") is service
    assert service.status_report()["ready"]
assert service.rows == []
```

Override `initialize()` to acquire resources and `shutdown()` to stop work.
Register cleanup directly after each acquisition with
`add_cleanup(callback, *args, **kwargs)`. The callbacks unwind in reverse
order even after partial initialization. Use the context manager or call
`safe_initialize()` and `safe_shutdown()` and check their boolean results.
The wrappers serialize calls. A ready repeat succeeds, a failed start rolls
back, and a closed instance cannot restart. When cleanup fails during an
exception, the original exception carries a secondary note. The monotonic
`uptime_seconds` counter freezes at shutdown. `registry.shutdown_all()` asks
ready members to stop in reverse registration order.

Inject JSON settings with `config=`. Nested mappings and arrays become
read-only mappings and tuples. For configuration files, call

```python
settings = {
    "kind": "catalog",
    "schema_version": 1,
    "security_locked_keys": ["source"],
    "source": "public",
    "batch": 4,
}
with Catalog.from_layers("catalog", config_json=settings,
                         input_json={"batch": 6}, set_pairs=["batch=8"],
                         required_locks=["source"]) as catalog:
    assert catalog.config["batch"] == 8
```

The shared resolver applies base, input and manual overrides in order.
The factory rejects new keys and checks required locks. Applications still
validate value types and domain limits. Status exposes the effective digest
and lifecycle metadata. Keep raw settings and override text private.

## Logging and depth

`LoggableBase(name, level=LogLevel.INFO, stream=..., log_file=...,
jsonl_path=..., trace_id=..., run_id=...)` creates a private logger. Omit any
sink you do not need. Pass `console=True` for standard error. The levels are
DEBUG, INFO, SUCCESS, WARNING, ERROR and CRITICAL. Call `log(level, event)`
or `log_debug`, `log_info`, `log_success`, `log_warning`, `log_error` and
`log_critical`. The default `LogSymbols` markers are ASCII. Opt in to
`unicode_symbols=True` for Unicode markers. Characters unavailable in the
target encoding are escaped.

Use `with owner.depth_scope():` or `with owner.span("scan"):` for nested
operations. A context-local token restores the previous `depth` on exit
even after an exception. `push_depth()` and `pop_depth()` are available for
paired callbacks. Long arrow prefixes are compacted.

Use `log_event("context.get", producer="load", consumer="report", key="note")`
to record an approved event with scalar metadata. JSON lines carry the
`pwos-class-flow-telemetry-v1` schema, UTC timestamp, sequence, thread,
run, trace, component, depth, status, duration and state version.
The sequence starts at one for each newly opened JSONL sink. Use a fresh
path per runtime. The registry shares one handle per path within that runtime.
`close_logging()` detaches handlers and closes owned files on final release.
A caller-owned stream stays open. `LoggingMixin.bind_logging(owner)` borrows
a logger, and closing the mixin only detaches the borrower.

Use short event codes and avoid raw object values, exception messages,
terminal text and credentials. Control characters are escaped. Field
filtering cannot recognize every sensitive value.

## Typed bindings and lineage

Create one `FlowContext()` per run. Its `run_id` and `trace_id` are fresh by
default. Supply the same trace ID across related runs for correlation.
`elapsed_seconds` uses a monotonic clock.

```python
from dataclasses import dataclass
from patchwork_os.class_flow import FlowContext

@dataclass(frozen=True)
class Note:
    title: str

ctx = FlowContext()
note = Note("Index")
ctx.put_obj("draft", note, producer="load")
reader = ctx.for_actor("count")
assert reader.require_obj("draft", Note) is note
assert reader.get_obj("absent", Note) is None
assert ctx.lineage()[0].consumers == ("count",)
```

Bind each nonempty key once. `None` is reserved for absent data.
`get_obj(key, expected_type=None, default=None)` returns the default if
missing. `require_obj(key, expected_type)` raises `KeyError` if missing.
Both raise `TypeError` on a type mismatch. A bound actor supplies its own
producer and consumer identity. A conflicting producer argument is rejected.

`lineage()` returns a tuple of frozen `ObjectLineageEdge` records. Use
`dataclasses.asdict` to project each record for JSON. The fields are key,
type name, producer, consumers, binding version and recorded UTC time.
`reads()` gives detached dictionaries with run ID, key, binding, producer,
consumer and read index. Repeated successful reads remain distinct.
Missing values, wrong types and inspecting metadata create no read edges.
Configure `max_bindings` and `max_reads` to bound the journal. A lookup over
budget raises before it hands out the object.

A reference retains identity and any mutable fields. Coordinate changes
explicitly. Stage new values to make failed steps reversible. Never rely
on a rollback to undo a mutation to an object or an external effect.

## Shared state

Create the store on the writer thread. Other threads can call read methods
or receive `store.read_only()`, a `ReadOnlyStateView`. A write from another
thread raises `PermissionError`. For a server, schedule requests through
one owner and publish a composite snapshot for fields that must agree.

```python
from patchwork_os.class_flow import SharedStateStore

store = SharedStateStore(capacities={"events": 2})
for number in range(3):
    store.append_record("events", {"n": number})
view = store.read_only()
assert view.get_records("events") == [{"n": 1}, {"n": 2}]
store.set_snapshot("summary", {"seen": 3})
restored = SharedStateStore.from_dict(view.to_dict())
assert restored.version == 4
```

Use `capacity=N` for dynamically named rings or `capacities={name: N}`
to declare the only accepted streams. Each successful write increments
`version` once, including evicting appends. Reads return detached JSON
values, with tuples represented by lists. Missing snapshots default to
`None`. `get_records(stream, limit=N)` returns the newest N records in
oldest-first order. `max_capacity`, `max_keys` and `max_value_bytes` bound
storage. `to_dict()` captures one consistent version. `from_dict()` validates
the document and restores declared rings under a fresh owner and lock.

## Plans, hooks and outcomes

```python
from patchwork_os.class_flow import (
    ConditionalStep, FlowOrchestrator, FlowStatus, FunctionStep, StepResult,
)

def count(actor):
    actor.put_obj("words", len(actor.require_obj("draft", Note).title.split()))
    return StepResult.success_result()

def summarize(actor):
    actor.put_obj("report", str(actor.require_obj("words", int)))
    return StepResult.success_result()

with FlowOrchestrator("plan") as run:
    run.add_step(FunctionStep("count", count, requires=("draft",)))
    run.add_step(ConditionalStep(
        "summarize", lambda c: c.require_obj("words", int) > 0, summarize))
    assert run.run(ctx) == FlowStatus.SUCCEEDED
    assert ctx.require_obj("report", str) == "1"
    assert run.get_summary()["success_count"] == 2
```

Use `add_steps(iterable)`, `insert_step(index, step)` and
`remove_step(name)` to edit an idle plan. Each step name must be unique.
Adding a new step makes the plan responsible for closing it, even if a
prior failure prevents it from running. A step already initialized by
its caller stays borrowed and that caller handles shutdown.

`remove_step(name)` returns the detached step or `None` if absent. Removal
leaves its resources open and releases the old plan's ownership. For a
plan-owned step, add the returned instance to another plan to transfer
cleanup responsibility, or call its `safe_shutdown()` yourself. This also
works after a completed run. A borrowed step remains borrowed after a move.

`requires` names input bindings and `depends_on` names successful steps in
earlier stages. A missing dependency skips work. Invalid dependency order,
including a cycle, is rejected before execution.

For a custom `FlowStep`, override `execute(context)`. The argument is a
bound actor view. Its `put_obj` stages new keys. Return exactly one
`StepResult.success_result()`, `failure_result("CODE")` or
`skipped_result("CODE")`. Use stable short codes. The frozen result derives
`success` from its sole state.

1. `should_run(context)` must return a boolean. The predicate cannot stage writes.
2. For an admitted step the runner calls `on_before_execute(context)`,
   `execute(context)` and `on_after_execute(context, result)`.
3. A failed result or exception triggers `on_error(context, error)`.
   `finally_step(context)` runs even for a false predicate. The first
   failure remains primary. Later failures appear in `secondary_codes`.
4. After successful cleanup, the coordinator commits new bindings. The
   context records the final result with `set_step_result`. Retrieve it
   by step name using `get_step_result`.

`run(context=None)` returns `FlowStatus`. The default stops new work on
failure. With `continue_on_error=True`, successful independent steps can
still publish. A mix of failures and successes yields `PARTIAL`. An
all-skipped run succeeds with a nonzero skipped count.

`timeline()` returns `ExecutionHistoryEntry` records in plan order with
monotonic start and finish times and terminal `StepState`. An unstarted
step has null timestamps. `get_summary()` and `summary_json()` report counts,
lineage and timings. `reset()` clears history and preserves the plan. Reuse
the plan with a fresh context. A simultaneous second run raises.

## Parallel publication and cancellation

`ParallelFlowOrchestrator(workers=4)` runs serial steps and named parallel
groups through the same hooks. Use `add_parallel_group(name, steps, join=...)`
to append a group and optional following serial step. Use `run()` for the
whole plan. `run_parallel_group(name, context)` runs only the selected
group, so it must be independent of earlier step results.

Every worker reads the same initial binding table. A parallel group accepts
scalars, recursively immutable tuples, frozen sets, frozen dataclasses and
read-only state views. A frozen dataclass containing a list fails preflight.
Treat the writer as idle while workers need a stable view. Each worker
stages its own new keys. The coordinator publishes in declaration order.
Colliding outputs abort publication for the group. Fail-fast discards the
entire failed group. Continuation publishes successful proposals. The join
can use `requires` to skip missing results.

`stop()` requests cooperative cancellation. Long callbacks should check
`context.cancelled` and use bounded I/O. Running threads are joined before
return. `safe_shutdown()` during work requests a stop and returns false
until execution ends. `OrchestratorState` distinguishes stopping, failure
and interruption. Keyboard interrupts propagate. No thread is forcibly
killed. Use a separate supervised process for work that cannot cooperate.

## Tier C and verification

For a detached JSON value, call `ctx.export_envelope("draft", serializer=asdict)`.
The `CrossProcessEnvelope` contains the payload, codec, schema, key, producer,
run, trace, consumer provenance, byte count and lowercase SHA-256 digest.
`verify_envelope(envelope, expected_digest=pinned)` raises on a mismatch.
Canonical bytes are sorted compact UTF-8 JSON with no newline. Empty consumer
lists are omitted from the hashed document. Non-string keys, nonfinite
numbers, unsupported objects, cycles and oversized documents are refused.

For a file handoff, give both contexts an owner-controlled local
`artifact_dir` and register a versioned codec on both sides, as in
[starter 02](../../examples/class_flow/02_typed_object_passaround_pipeline.py).
Call `cross_process_envelope(key)` on the sender. It atomically publishes
and verifies a regular file named by digest. Serialize the descriptor with
`dataclasses.asdict` and JSON. Rebuild it with `CrossProcessEnvelope(**doc)`
on the receiver and call `import_envelope(envelope, expected_digest=pinned)`.
The receiver verifies the bounded file and metadata before invoking the
registered decoder. `upstream[key]` retains the original run, trace and digest.

Use one writer per private directory, with owner-only permissions on POSIX
and a private ACL on Windows. Use independently trusted digests. A checksum
alone cannot establish who sent a document. Keep codecs explicit and local,
validate payloads, and never reconstruct classes from arbitrary import names.
