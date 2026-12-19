# SPDX-License-Identifier: Apache-2.0
"""Bounded graph projection. Source paths are never derived from HTTP parameters."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import stat
import sys

from . import code_graph, llm_wiki
from .class_flow import FlowComponentBase
from ._cmd_files import bounded_read, canonical, checked, digest


@dataclass(frozen=True)
class SourceSet:
    wiki: Path
    code: Path


@dataclass(frozen=True)
class GraphSnapshot:
    revision: str
    nodes: tuple
    edges: tuple
    warnings: dict

    def public(self):
        return vars(self)

    def inspect(self, node_id):
        node = next((n for n in self.nodes if n["id"] == node_id), None)
        if not node:
            return None
        return dict(revision=self.revision, node=node,
                    incoming=[e for e in self.edges if e["to"] == node_id],
                    outgoing=[e for e in self.edges if e["from"] == node_id])


def _sources(sources, limits):
    count = total = 0
    for base, suffix in ((sources.wiki, ".md"), (sources.code, ".py")):
        pending = [base]
        while pending:
            folder = pending.pop()
            if not stat.S_ISDIR(checked(folder).st_mode):
                raise ValueError("invalid source directory")
            children = []
            for path in folder.iterdir():
                if path.name.startswith(".") or path.name in {
                        "__pycache__", "resources", "build", "dist", "venv", "node_modules"}:
                    continue
                count += 1
                if count > limits["max_files"]:
                    raise ValueError("source entry budget")
                children.append(path)
            for path in sorted(children):
                info = checked(path)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                elif path.suffix == suffix:
                    data = bounded_read(path, min(limits["max_file_bytes"], limits["max_source_bytes"] - total))
                    total += len(data)
                    yield path.relative_to(base).as_posix(), data.decode("utf-8")


def _identifier(kind, *parts):
    return kind + ":" + digest(canonical(parts))[:32]


def _import_target(module, target, is_package, modules):
    base, _, symbol = target.partition(":")
    relative = len(base) - len(base.lstrip("."))
    if relative:
        package = module.split(".") if module else []
        ascend = relative - 1 if is_package else relative
        if ascend > len(package):
            return None
        base = ".".join(filter(None, [*package[:len(package) - ascend], base[relative:]]))
    candidate = ".".join(filter(None, (base, symbol)))
    matches = modules.get(candidate, modules.get(base, ()))
    return matches[0] if len(matches) == 1 else None


class KnowledgeMapService(FlowComponentBase):
    def scan(self, context):
        sources = context.require_obj("sources", SourceSet)
        limits = self.config["limits"]
        self.nodes, self.edges = [], []
        self.warnings = Counter(broken_links=0, syntax_errors=0, unresolved_imports=0,
                                missing_layers=sum(not (sources.wiki / k).is_dir()
                                                   for k in llm_wiki.REQUIRED_LAYERS))
        pages, modules = {}, defaultdict(list)
        links, imports = [], []
        for path, text in _sources(sources, limits):
            if path.endswith(".md"):
                _, body = llm_wiki.parse_frontmatter(text)
                doc = code_graph.extract_markdown(path, body)
                if doc["findings"]:
                    raise ValueError("nonportable Markdown")
                pages[path] = self._node("markdown", [path], path, path=path)
                links.extend((pages[path], e["target"]) for e in doc["edges"] if e["kind"] == "md_link")
            else:
                ast = code_graph.extract_python(path, text)
                self.warnings["syntax_errors"] += len(ast["errors"])
                symbols = {}
                occurrences = Counter()
                for symbol in ast["symbols"]:
                    qual = symbol["qualname"]
                    occurrences[qual] += 1
                    node = self._node("code", [path, qual, occurrences[qual]], symbol["name"],
                                      path=path, symbol=symbol["kind"], qualname=qual,
                                      line=symbol["lineno"], end_line=symbol["end_lineno"])
                    symbols[qual] = node
                    if symbol["kind"] == "module":
                        module = "" if qual == "__init__" else qual.removesuffix(".__init__")
                        modules[module].append(node)
                    else:
                        self._edge(symbols[qual.rpartition(".")[0]], node, "defines")
                for edge in ast["edges"]:
                    imports.append((symbols[edge["src_symbol"]], module, edge["target"],
                                    Path(path).name == "__init__.py"))
            if len(imports) + len(links) + len(self.edges) > limits["max_edges"]:
                raise ValueError("edge budget")
        targets = set()
        for source, target in links:
            if target in pages:
                targets.add(target)
                self._edge(source, pages[target], "links_to")
            else:
                self.warnings["broken_links"] += 1
        self.warnings["orphans"] = len(pages.keys() - targets - {"index.md"})
        for source, module, target, package in imports:
            resolved = _import_target(module, target, package, modules)
            if resolved:
                self._edge(source, resolved, "imports")
            elif target.partition(":")[0].partition(".")[0] not in sys.stdlib_module_names:
                self.warnings["unresolved_imports"] += 1
        # Reserve four services and up to three bindings and six edges per
        # retained run. Preflight and startup must admit the same graph.
        maximum = limits["max_retained_runs"]
        if (len(self.nodes) + 4 + 3 * maximum > limits["max_nodes"]
                or len(self.edges) + 6 * maximum > limits["max_edges"]):
            raise ValueError("insufficient graph budget")
        self.static_size = len(self.nodes), len(self.edges)
        context.put_obj("graph", self._snapshot())

    def _node(self, kind, identity, label, **detail):
        if len(self.nodes) >= self.config["limits"]["max_nodes"]:
            raise ValueError("node budget")
        key = _identifier(kind, *identity)
        self.nodes.append(dict(id=key, kind=kind, label=label, state="ready", detail=detail))
        return key

    def _edge(self, source, target, kind, **fields):
        if len(self.edges) >= self.config["limits"]["max_edges"]:
            raise ValueError("edge budget")
        self.edges.append({"id": _identifier(kind, source, target, len(self.edges)),
                           "from": source, "to": target, "kind": kind, **fields})

    def _snapshot(self):
        revision = digest(canonical([self.nodes, self.edges, self.warnings]))
        return GraphSnapshot(revision, tuple(self.nodes), tuple(self.edges), dict(self.warnings))

    def project(self, components, runs):
        """Coordinator only. Replace the live suffix, preserving older published snapshots."""
        n, e = self.static_size
        del self.nodes[n:]
        del self.edges[e:]
        actors = {name: self._node("component", [self.run_id, name], name, component=name)
                  for name in components}
        bindings = {}
        for run in runs:
            for read in run["reads"]:
                key = (read["run_id"], read["binding"])
                if key not in bindings:
                    bindings[key] = self._node("lineage", key, read["key"], **read)
                    self._edge(actors[read["producer"]], bindings[key], "produces")
                self._edge(bindings[key], actors[read["consumer"]], "consumed_by", read=read)
        return self._snapshot()
