# SPDX-License-Identifier: Apache-2.0
"""Serial and bounded parallel execution with a single publication point."""

from __future__ import annotations

import json
import re
import threading
from abc import abstractmethod
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack
from contextvars import copy_context
from dataclasses import asdict, dataclass, fields, is_dataclass, replace
from enum import StrEnum, auto
from time import monotonic_ns

from .component import FlowComponentBase
from .context import FlowContext, _Actor, _Stage, _name, _positive
from .shared_state import ReadOnlyStateView


class OrchestratorState(StrEnum):
    IDLE = auto()
    RUNNING = auto()
    STOPPING = auto()
    COMPLETED = auto()
    FAILED = auto()
    CANCELLED = auto()
    INTERRUPTED = auto()


class StepState(StrEnum):
    PENDING = auto()
    RUNNING = auto()
    SUCCEEDED = auto()
    FAILED = auto()
    SKIPPED = auto()
    CANCELLED = auto()


class FlowStatus(StrEnum):
    PENDING = auto()
    RUNNING = auto()
    SUCCEEDED = auto()
    PARTIAL = auto()
    FAILED = auto()
    CANCELLED = auto()


@dataclass(frozen=True)
class StepResult:
    state: StepState
    code: str
    step_id: str = ""
    duration_ns: int = 0
    published_keys: tuple[str, ...] = ()
    secondary_codes: tuple[str, ...] = ()

    def __post_init__(self):
        if not isinstance(self.state, StepState) or self.state in {StepState.PENDING, StepState.RUNNING}:
            raise ValueError("terminal step state required")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", self.code):
            raise ValueError("use a short event code")
        if self.published_keys and not self.success:
            raise ValueError("only successful steps publish")

    @property
    def success(self):
        return self.state is StepState.SUCCEEDED

    @classmethod
    def success_result(cls, code="OK"):
        return cls(StepState.SUCCEEDED, code)

    @classmethod
    def failure_result(cls, code="FAILED"):
        return cls(StepState.FAILED, code)

    @classmethod
    def skipped_result(cls, code="SKIPPED"):
        return cls(StepState.SKIPPED, code)


@dataclass(frozen=True)
class ExecutionHistoryEntry:
    plan_index: int
    started_ns: int | None
    finished_ns: int | None
    result: StepResult


_DETACHED = object()


class FlowStep(FlowComponentBase):
    def __init__(self, name, *, requires=(), depends_on=(), **kwargs):
        super().__init__(_name(name), **kwargs)
        self.requires = tuple(map(_name, requires))
        self.depends_on = tuple(map(_name, depends_on))
        self._users = set()
        self._shutdown_requested = False
        self._plan_owner = None

    def _attach(self, owner):
        with self._lifecycle_lock:
            # A ready step supplied by its own caller is borrowed. A transferred
            # step carries its cleanup obligation even when it is already ready.
            if self._plan_owner is _DETACHED or (self._plan_owner is None and self._phase == "NEW"):
                self._plan_owner = owner

    def _detach(self, owner):
        with self._lifecycle_lock:
            if self._plan_owner is owner:
                self._plan_owner = _DETACHED

    def _acquire(self, cancel, active):
        """Keep resources live until all users have joined their workers."""
        with self._lifecycle_lock:
            if self._shutdown_requested or not self.safe_initialize():
                return False
            self._users.add(cancel)
            active.callback(self._release_user, cancel)
            return True

    def _release_user(self, cancel):
        with self._lifecycle_lock:
            self._users.remove(cancel)
            if not self._users and self._shutdown_requested:
                self.__exit__(None, None, None)

    def safe_shutdown(self):
        with self._lifecycle_lock:
            if self._users:
                self._shutdown_requested = True
                for cancel in self._users:
                    cancel.set()
                return False
            return super().safe_shutdown()

    def should_run(self, context):
        return True

    def on_before_execute(self, context):
        pass

    @abstractmethod
    def execute(self, context) -> StepResult:
        """Return terminal metadata. Publish objects via the supplied actor view."""

    def on_after_execute(self, context, result):
        pass

    def on_error(self, context, error):
        pass

    def finally_step(self, context):
        pass


class FunctionStep(FlowStep):
    def __init__(self, name, fn, **kwargs):
        super().__init__(name, **kwargs)
        self.fn = fn

    def execute(self, context):
        return self.fn(context)


class ConditionalStep(FunctionStep):
    def __init__(self, name, predicate, fn, **kwargs):
        super().__init__(name, fn, **kwargs)
        self.predicate = predicate

    def should_run(self, context):
        return self.predicate(context)


@dataclass(frozen=True)
class _Group:
    name: str
    steps: tuple[FlowStep, ...]
    parallel: bool = False


def _immutable(obj):
    if obj is None or type(obj) in (str, int, float, bool, bytes, ReadOnlyStateView):
        return True
    if type(obj) in (tuple, frozenset):
        return all(map(_immutable, obj))
    if is_dataclass(obj) and not isinstance(obj, type) and obj.__dataclass_params__.frozen:
        return all(_immutable(getattr(obj, f.name)) for f in fields(obj))
    return False


def _unstarted(index, name, result=None):
    result = result or StepResult(StepState.CANCELLED, "NOT_STARTED")
    return ExecutionHistoryEntry(index, None, None, replace(result, step_id=name))


def _failure(result, code):
    if result.state is StepState.FAILED:
        return replace(result, secondary_codes=(*result.secondary_codes, code))
    return StepResult.failure_result(code)


def _run_step(index, step, actor):
    """Stage writes until all hooks, including cleanup, have returned."""
    if actor.cancelled:
        return _unstarted(index, step.name)
    if (any(key not in actor._stage.available for key in step.requires)
            or any(not actor.get_step_result(key).success for key in step.depends_on)):
        return _unstarted(index, step.name, StepResult.skipped_result("MISSING_DEPENDENCY"))

    start = monotonic_ns()
    result = StepResult.skipped_result("CONDITION_FALSE")
    error = None

    def handle_error(outcome, exc):
        try:
            step.on_error(actor, exc)
        except Exception:
            return _failure(outcome, "ON_ERROR_FAILED")
        return outcome

    try:
        code = "PREDICATE_FAILED"
        selected = step.should_run(actor)
        if type(selected) is not bool:
            raise TypeError("predicate must return bool")
        if selected:
            actor._stage.writable = True
            code = "BEFORE_FAILED"
            step.on_before_execute(actor)
            code = "EXECUTE_FAILED"
            proposal = step.execute(actor)
            if (not isinstance(proposal, StepResult) or proposal.published_keys
                    or proposal.secondary_codes or proposal.step_id not in ("", step.name)
                    or proposal.state == StepState.CANCELLED):
                raise TypeError("expected an uncommitted StepResult")
            result = proposal
            code = "AFTER_FAILED"
            step.on_after_execute(actor, result)
    except Exception as exc:
        error = exc
        result = _failure(result, code)
    finally:
        actor._stage.writable = False
        if result.state == StepState.FAILED:
            result = handle_error(result, error or RuntimeError(result.code))
        try:
            step.finally_step(actor)
        except Exception as exc:
            failed = result.state == StepState.FAILED
            result = _failure(result, "CLEANUP_FAILED")
            if not failed:
                result = handle_error(result, exc)
    end = monotonic_ns()
    result = replace(result, step_id=step.name, duration_ns=end - start)
    return ExecutionHistoryEntry(index, start, end, result)


class FlowOrchestrator(FlowComponentBase):
    def __init__(self, name=None, *, continue_on_error=False, **kwargs):
        super().__init__(name, **kwargs)
        self.continue_on_error = continue_on_error
        self._plan = []
        self._owner = object()
        self.add_cleanup(self._close_steps)
        self._gate = threading.RLock()
        self._cancel = threading.Event()
        self._running = False
        self._shutdown_requested = False
        self.reset()

    def _require_idle(self):
        if self._running:
            raise RuntimeError("flow already running")

    def _close_steps(self):
        # Walk the live plan once. Per-step callbacks would retain removed
        # steps and could close resources already transferred to a new owner.
        with ExitStack() as cleanup:
            for group in self._plan:
                for step in group.steps:
                    if step._plan_owner is self._owner and step._phase in {"NEW", "READY"}:
                        cleanup.callback(step.__exit__, None, None, None)

    def reset(self):
        with self._gate:
            self._require_idle()
            self._cancel.clear()
            self._history = []
            self._duration = 0
            self.context = None
            self.state = OrchestratorState.IDLE
            self.status = FlowStatus.PENDING

    def _insert(self, index, groups):
        with self._gate:
            self._require_idle()
            if self._phase not in {"NEW", "READY"}:
                raise RuntimeError("cannot add steps to a closed plan")
            candidate = list(self._plan)
            candidate[index:index] = groups
            ids = [s.name for g in candidate for s in g.steps]
            if len(set(ids)) != len(ids) or len({g.name for g in candidate}) != len(candidate):
                raise ValueError("duplicate plan entry")
            for group in groups:
                for step in group.steps:
                    step._attach(self._owner)
            self._plan = candidate
        return self

    def add_step(self, step):
        return self.add_steps([step])

    def add_steps(self, steps):
        return self._insert(len(self._plan), [_Group(s.name, (s,)) for s in steps])

    def insert_step(self, index, step):
        return self._insert(index, [_Group(step.name, (step,))])

    def remove_step(self, name) -> FlowStep | None:
        """Detach without closing. The caller can transfer the step or release it."""
        with self._gate:
            self._require_idle()
            for i, group in enumerate(self._plan):
                step = next((s for s in group.steps if s.name == name), None)
                if step is not None:
                    rest = tuple(s for s in group.steps if s is not step)
                    step._detach(self._owner)
                    if rest:
                        self._plan[i] = replace(group, steps=rest)
                    else:
                        del self._plan[i]
                    return step
        return None

    def stop(self):
        with self._gate:
            if self._running and self.status is FlowStatus.RUNNING:
                self._cancel.set()
                self.state = OrchestratorState.STOPPING

    def safe_shutdown(self):
        with self._gate:
            if self._running:
                self._shutdown_requested = True
                self.stop()
                return False
            return super().safe_shutdown()

    def run(self, context=None) -> FlowStatus:
        return self._run(context, None)

    def _run(self, context, group_name):
        with self._gate:
            self._require_idle()
            plan = tuple(g for g in self._plan if group_name is None or
                         (g.parallel and g.name == group_name))
            if group_name is not None and not plan:
                raise KeyError(group_name)
            prior = set()
            for group in plan:
                if any(not prior.issuperset(step.depends_on) for step in group.steps):
                    raise ValueError("dependencies must belong to earlier stages")
                prior.update(s.name for s in group.steps)
            if not self.safe_initialize():
                raise RuntimeError("flow cannot start")
            self.reset()
            self.context = context if context is not None else FlowContext()
            self._running = True
            self.state = OrchestratorState.RUNNING
            self.status = FlowStatus.RUNNING
        start = monotonic_ns()
        try:
            with ExitStack() as active:
                for group in plan:
                    self._run_group(group, active)
            with self._gate:
                results = [entry.result for entry in self._history]
                if any(r.state == StepState.FAILED for r in results):
                    self.state = OrchestratorState.FAILED
                    partial = self.continue_on_error and any(r.success for r in results)
                    self.status = FlowStatus.PARTIAL if partial else FlowStatus.FAILED
                elif self._cancel.is_set():
                    self.state = OrchestratorState.CANCELLED
                    self.status = FlowStatus.CANCELLED
                else:
                    self.state = OrchestratorState.COMPLETED
                    self.status = FlowStatus.SUCCEEDED
                return self.status
        except BaseException as exc:
            with self._gate:
                self.status = FlowStatus.FAILED
                self.state = (OrchestratorState.FAILED if isinstance(exc, Exception)
                              else OrchestratorState.INTERRUPTED)
                remaining = [s for group in plan for s in group.steps][len(self._history):]
                for step in remaining:
                    entry = _unstarted(len(self._history), step.name)
                    self.context.set_step_result(step.name, entry.result)
                    self._history.append(entry)
            raise
        finally:
            with self._gate:
                self._duration = monotonic_ns() - start
                self._running = False
                if self._shutdown_requested:
                    self.safe_shutdown()

    def _run_group(self, group, active):
        offset = len(self._history)
        inputs = self.context._stage_inputs()
        if group.parallel and not self._cancel.is_set() and not all(map(_immutable, inputs.values())):
            raise TypeError("parallel input must be recursively immutable or a read-only view")
        actors = [_Actor(self.context, s.name, _Stage(inputs.keys(), self._cancel))
                  for s in group.steps]
        entries = [_unstarted(offset + i, s.name) for i, s in enumerate(group.steps)]
        admitted = []
        for i, step in enumerate(group.steps):
            if self._cancel.is_set():
                break
            if not step._acquire(self._cancel, active):
                entries[i] = _unstarted(offset + i, step.name, StepResult.failure_result("INIT_FAILED"))
                if not self.continue_on_error:
                    self._cancel.set()
                continue
            admitted.append(i)

        def execute(i):
            # Each task owns its slot. Preserve completed peers even when another
            # future raises before the coordinator collects their results.
            start = monotonic_ns()
            step = group.steps[i]
            try:
                entries[i] = _run_step(offset + i, step, actors[i])
            except BaseException:
                end = monotonic_ns()
                result = StepResult(StepState.CANCELLED, "INTERRUPTED", step.name, end - start)
                entries[i] = ExecutionHistoryEntry(offset + i, start, end, result)
                raise

        try:
            if group.parallel:
                self._fan_out(admitted, execute, entries)
            elif admitted:
                execute(0)
        except BaseException:
            with self._gate:
                self.context._merge(actors, set())
                for entry in entries:
                    self.context.set_step_result(entry.result.step_id, entry.result)
                    self._history.append(entry)
            raise
        with self._gate:
            if not self.continue_on_error and any(e.result.state is StepState.FAILED for e in entries):
                self._cancel.set()
            publish = {e.result.step_id for e in entries if e.result.success and not self._cancel.is_set()}
            try:
                self.context._merge(actors, publish)
            except (ValueError, OverflowError):
                entries = [replace(e, result=replace(StepResult.failure_result("MERGE_FAILED"),
                                                    step_id=e.result.step_id,
                                                    duration_ns=e.result.duration_ns))
                           if e.result.step_id in publish else e for e in entries]
                publish.clear()
                if not self.continue_on_error:
                    self._cancel.set()
            for actor, entry in zip(actors, entries):
                if actor.name in publish:
                    result = replace(entry.result, published_keys=tuple(actor._stage.pending))
                    entry = replace(entry, result=result)
                self.context.set_step_result(actor.name, entry.result)
                self._history.append(entry)

    def timeline(self):
        with self._gate:
            return tuple(self._history)

    def get_summary(self):
        with self._gate:
            results = [e.result for e in self._history]
            ctx = self.context
            return dict(status=self.status.value, duration_ns=self._duration,
                        run_id=ctx.run_id if ctx else None, trace_id=ctx.trace_id if ctx else None,
                        success_count=sum(r.success for r in results),
                        failure_count=sum(r.state == StepState.FAILED for r in results),
                        skipped_count=sum(r.state == StepState.SKIPPED for r in results),
                        cancelled_count=sum(r.state == StepState.CANCELLED for r in results),
                        secondary_count=sum(len(r.secondary_codes) for r in results),
                        timeline=[asdict(e) for e in self._history],
                        lineage=[asdict(edge) for edge in ctx.lineage()] if ctx else [])

    summary = get_summary

    def summary_json(self):
        return json.dumps(self.get_summary(), sort_keys=True)


class ParallelFlowOrchestrator(FlowOrchestrator):
    def __init__(self, name=None, *, workers=4, **kwargs):
        self.workers = _positive(workers)
        super().__init__(name, **kwargs)

    def add_parallel_group(self, name, steps, *, join=None):
        steps = tuple(steps)
        if not steps:
            raise ValueError("empty parallel group")
        groups = [_Group(_name(name), steps, True)]
        if join is not None:
            groups.append(_Group(join.name, (join,)))
        return self._insert(len(self._plan), groups)

    def run_parallel_group(self, name, context=None):
        return self._run(context, _name(name))

    def _fan_out(self, admitted, execute, entries):
        remaining = iter(admitted)
        futures = {}
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            try:
                while True:
                    while len(futures) < self.workers and not self._cancel.is_set():
                        index = next(remaining, None)
                        if index is None:
                            break
                        futures[pool.submit(copy_context().run, execute, index)] = index
                    if not futures:
                        break
                    done, _ = wait(futures, return_when=FIRST_COMPLETED)
                    for future in done:
                        index = futures.pop(future)
                        if future.cancelled():
                            continue
                        future.result()
                        if entries[index].result.state == StepState.FAILED and not self.continue_on_error:
                            self._cancel.set()
                    if self._cancel.is_set():
                        for future in futures:
                            future.cancel()
            except BaseException:
                self._cancel.set()
                for future in futures:
                    future.cancel()
                raise
