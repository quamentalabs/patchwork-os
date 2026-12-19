# SPDX-License-Identifier: Apache-2.0
"""Own a file for exactly the lifetime of a component."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from patchwork_os.class_flow import ComponentRegistry, FlowComponentBase, LoggableBase


class Indexer(FlowComponentBase):
    def initialize(self):
        self.pages = []
        self.add_cleanup(self.pages.clear)

    def add(self, page):
        with self.depth_scope():
            self.pages.append(page)
            self.log_event("page.added", count=len(self.pages))


def main():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "events.jsonl"
        runtime = ComponentRegistry()
        with LoggableBase("reader", log_file=path.with_suffix(".log")) as reader:
            reader.log_info("index.start")
            with Indexer("reader", registry=runtime, jsonl_path=path) as index:
                with Indexer("reader") as independent:
                    if independent.registry is runtime:
                        raise RuntimeError("unexpected shared runtime")
                index.add("index.md")
                if index.depth or runtime.get("reader") is not index:
                    raise RuntimeError("invalid depth or identity")
        released = path.rename(path.with_name("complete.jsonl"))
        rows = [json.loads(line) for line in released.read_bytes().splitlines()]
        if index.pages or runtime.list_components() or [r["call_depth"] for r in rows] != [0, 1, 0]:
            raise RuntimeError("lifecycle check failed")
        print(json.dumps({"ok": True, "records": len(rows)}))


if __name__ == "__main__":
    main()
