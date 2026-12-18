---
name: pwos-code-graph
alias: code-graph
description: Native pure-stdlib SQLite WAL plus FTS5 code graph over Python AST symbols and plain-Markdown links with incremental rebuild, broken-link and portability reports and zero Node or network use.
category: code-intelligence
tier: tier-2-methodology-shim
paradigms:
  - zero-telemetry
  - incremental-index
  - plain-markdown
---

# Patchwork-OS Code Graph (pwos-code-graph)

## Overview

This procedure builds and queries a local code graph with `patchwork_os.code_graph` (`pwos code-graph`). One SQLite file in WAL mode holds files, symbols (module, class, function, method, Markdown heading), edges (imports and relative Markdown links) and portability findings, with an FTS5 index for ranked symbol search.

## Invariants

- Pure Python standard library: no Node, no npm, no language server and no network call.
- A file whose SHA-256 is unchanged keeps its rows; a changed file has all rows replaced; a removed file loses all rows, so an incremental build equals a full rebuild.
- When the local SQLite build lacks FTS5 the index still builds and search reports `engine: like` instead of failing.
- Markdown links inside fenced code blocks are ignored; external schemes are recorded as `md_external` and never fetched.
- Wiki-style double-bracket links and vault URI schemes are recorded as portability findings, keeping the knowledge hub plain Markdown.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Configure the Scope

Copy `config/code_graph.example.json` or overlay it with input-json to set `graph.repo_root`, `graph.db_path` (default under the ignored `.patchwork/` directory), include patterns and excluded directories.

### Stage 2: Build Incrementally

Run `pwos code-graph --config-json config/code_graph.example.json build`. Read `indexed`, `unchanged`, `removed`, `journal_mode` and `fts5` from the receipt.

### Stage 3: Query Symbols and Neighbors

Run `search` with `--set query=<text>` for BM25-ranked symbols, or `neighbors` with `--set path=<file>` for inbound and outbound edges before editing a file.

### Stage 4: Gate Links and Portability

Run `links` and require `plain_markdown_ok: true` and an empty `broken_links` list for the documents you touched before claiming the knowledge hub is consistent.

## Artifacts and Verification Gates

- Build receipt with table counts, `journal_mode: wal` and the effective config digest.
- `tests/test_code_graph.py` covering schema, incremental rebuild, link resolution, portability findings and a CLI run over this repository.

## Hard Boundaries

- Never commit the graph database; it is a derived cache.
- Never follow external links or symlinks while indexing.
- Never treat a search hit as proof of behavior; open the cited file and line first.
