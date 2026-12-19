# SPDX-License-Identifier: Apache-2.0
"""One state owner, parallel readers and a join that survives a failed branch."""

import json

from patchwork_os.class_flow import (
    FlowContext, FlowStatus, FunctionStep, ParallelFlowOrchestrator,
    ReadOnlyStateView, SharedStateStore, StepResult,
)


def counter(key, predicate):
    def count(actor):
        view = actor.require_obj("view", ReadOnlyStateView)
        rows = view.get_records("pages")
        actor.put_obj(key, sum(predicate(row) for row in rows))
        return StepResult.success_result()
    return FunctionStep(key, count)


def unavailable(actor):
    raise RuntimeError("optional reader unavailable")


def join(actor):
    actor.put_obj("counts", (actor.require_obj("all", int), actor.require_obj("drafts", int)))
    return StepResult.success_result()


def main():
    state = SharedStateStore(capacities={"pages": 3})
    for draft in (False, True, True):
        state.append_record("pages", {"draft": draft})
    ctx = FlowContext()
    ctx.put_obj("view", state.read_only(), producer="owner")
    with ParallelFlowOrchestrator("index", continue_on_error=True) as engine:
        engine.add_parallel_group("scan", [
            counter("all", lambda row: True),
            FunctionStep("optional", unavailable),
            counter("drafts", lambda row: row["draft"]),
        ], join=FunctionStep("join", join, requires=("all", "drafts")))
        status = engine.run(ctx)
        if status != FlowStatus.PARTIAL or engine.get_summary()["failure_count"] != 1:
            raise RuntimeError("unexpected failure policy")
    state.set_snapshot("counts", ctx.require_obj("counts", tuple))
    restored = SharedStateStore.from_dict(state.to_dict())
    counts = restored.get_snapshot("counts")
    if counts != [3, 2] or restored.version != state.version:
        raise RuntimeError("invalid join")
    print(json.dumps(dict(ok=True, counts=counts, version=restored.version, status=status)))


if __name__ == "__main__":
    main()
