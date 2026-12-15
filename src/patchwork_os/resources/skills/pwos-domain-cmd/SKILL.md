---
name: pwos-domain-cmd
alias: domain-cmd
description: Content-addressed immutable snapshot store and loopback-only domain viewer with monotonic latest projection, foreign-PID preservation, and pre-action receipt gates.
category: domain-observability
tier: tier-2-methodology-shim
paradigms:
  - content-addressed-history
  - atomic-replace
  - loopback-only
---

# Patchwork-OS Domain Snapshot Viewer (pwos-domain-cmd)

## Overview

This generalized procedure defines the single-entry domain command pattern for ingesting structured domain snapshots into an immutable SHA-256 content-addressed store and serving a read-only loopback viewer without risking backfill rollback or partial writes on network filesystems.

## Invariants

- Every published snapshot is canonicalized (`sort_keys=True`, `allow_nan=False`), hashed with SHA-256, and written atomically via same-directory temp file plus `fsync` and `os.replace`.
- Backfilling historical timestamps never rolls back `latest.json` when a newer `as_of` timestamp is already projected.
- Graph snapshots reject future-dated nodes, duplicate node IDs, and dangling edges before writing.
- The loopback viewer enforces strict `Host` header validation and a locked `Content-Security-Policy` header (`frame-ancestors 'none'`).
- Lifecycle commands (`--status`, `--audit-duplicates`, `--restart`, `--shutdown`, `--no-browser`) preserve `FOREIGN_HOST_PID_RECORD` bindings, never terminate listeners by port alone, and fail-closed on pre-action receipt gates.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Validate Inputs and Timestamp Boundaries

Load `config-json`, optional `input-json`, and explicit overrides. Verify every node carries valid required fields, unique IDs, no future dates beyond `as_of`, and valid edge endpoints.

### Stage 2: Publish Immutable Content-Addressed History

Serialize normalized view graphs canonically, compute the 64-hex SHA-256 digest, write `history/<sha256>.json` atomically, verify read-back digest parity, and record timestamp metadata under `dates/<sha256>.txt`.

### Stage 3: Advance Monotonic Latest Pointer Safely

Compare the published snapshot `as_of` timestamp against existing `latest.json`. Advance `latest.json` atomically only when the incoming snapshot is equal to or newer than the current live projection.

### Stage 4: Serve Read-Only Loopback Viewer with Strict Guards

Bind `ThreadingHTTPServer` strictly to `127.0.0.1:<port>`, validate `Host` headers on every GET request, verify stored SHA-256 hashes prior to serving historical versions, and attach `Cache-Control: no-store` plus strict CSP headers.

## Artifacts and Verification Gates

- Published 64-hex SHA-256 snapshot digest and `history/<sha256>.json` integrity verification.
- Monotonic backfill unit test proving an older snapshot leaves `latest.json` unchanged.
- Foreign-host PID preservation and pre-action receipt gate freshness tests.
- Loopback Host guard test proving foreign Host headers return HTTP 403.

## Hard Boundaries

- Never perform non-atomic in-place file writes on shared SMB/CIFS or networked stores.
- Never allow a read-only viewer route to trigger external side effects or execution.
- Never embed private credentials, personal records, or unredacted secrets in snapshot bundles.
