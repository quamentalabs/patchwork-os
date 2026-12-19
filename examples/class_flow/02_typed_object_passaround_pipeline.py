# SPDX-License-Identifier: Apache-2.0
"""Share a real object locally and export a verified copy for a second run."""

import json
from dataclasses import asdict, dataclass
from tempfile import TemporaryDirectory

from patchwork_os.class_flow import (
    ConditionalStep, FlowContext, FlowOrchestrator, FlowStatus, FunctionStep, StepResult,
)


@dataclass(frozen=True)
class Note:
    title: str


@dataclass(frozen=True)
class Count:
    words: int


def count(actor):
    note = actor.require_obj("draft", Note)
    actor.put_obj("count", Count(len(note.title.split())))
    return StepResult.success_result()


def report(actor):
    value = actor.require_obj("count", Count)
    actor.put_obj("summary", f"{value.words} word")
    return StepResult.success_result()


def main():
    with TemporaryDirectory() as directory:
        # Fixed fixture identifiers give this example reproducible envelope bytes.
        ctx = FlowContext(run_id="run-1", trace_id="trace-1", artifact_dir=directory)
        recipient = FlowContext(artifact_dir=directory)
        for run in (ctx, recipient):
            run.register_codec(Note, "note.v1", asdict, lambda value: Note(**value))
        original = Note("Index")
        ctx.put_obj("draft", original, producer="load")
        envelope = ctx.cross_process_envelope("draft")
        pinned = "b4dc3e4425fcd4c9830fc12c68700d87886d5fe814a876375c2dd053f271f84b"
        rebuilt = recipient.import_envelope(envelope, expected_digest=pinned)
        with FlowOrchestrator("pipeline") as pipeline:
            pipeline.add_step(FunctionStep("count", count))
            pipeline.add_step(ConditionalStep(
                "report", lambda c: c.require_obj("count", Count).words == 1, report))
            if pipeline.run(ctx) != FlowStatus.SUCCEEDED:
                raise RuntimeError("pipeline failed")
        if (rebuilt != original or rebuilt is original or ctx.require_obj("draft", Note) is not original
                or ctx.require_obj("summary", str) != "1 word"):
            raise RuntimeError("handoff mismatch")
        edges = [(edge.key, edge.producer, reader)
                 for edge in ctx.lineage() for reader in edge.consumers]
        print(json.dumps(dict(ok=True, count=ctx.require_obj("count", Count).words,
                              edges=edges, sha256=envelope.sha256)))


if __name__ == "__main__":
    main()
