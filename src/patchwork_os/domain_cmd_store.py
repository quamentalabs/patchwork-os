# SPDX-License-Identifier: Apache-2.0
"""Clean-room content-addressed immutable snapshot store and loopback viewer contract.

Generalizes the domain-cmd single-entry viewer pattern:
  - Content-addressed immutable history (`history/<sha256>.json`)
  - Atomic write via temporary file + `fsync` + `os.replace` (CIFS/SMB safe)
  - Monotonic `latest.json` guard: older backfills NEVER roll back the live projection
  - Strict loopback Host header check and Content-Security-Policy header
  - Foreign-host PID record preservation and pre-action receipt gate validation
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from .fs_safety import atomic_write_bytes

SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"


class DomainStoreError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def canonical_encode(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def digest_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse_timestamp(ts: str) -> datetime:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DomainStoreError("TIMESTAMP_INVALID", ts) from exc


def validate_graph_snapshot(graph: Mapping[str, Any], as_of: str) -> dict[str, Any]:
    as_of_date = parse_timestamp(as_of).date().isoformat()
    nodes = graph.get("nodes")
    edges = graph.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise DomainStoreError("GRAPH_SHAPE_INVALID", "nodes and edges lists are required")
    seen_ids: set[str] = set()
    normalized_nodes: list[dict[str, Any]] = []
    for n in nodes:
        if not isinstance(n, Mapping):
            raise DomainStoreError("NODE_INVALID")
        for req in ("id", "label", "kind", "source", "detail", "as_of"):
            if not isinstance(n.get(req), str) or not n[req].strip():
                raise DomainStoreError("NODE_FIELD_INVALID", req)
        if n["as_of"][:10] > as_of_date:
            raise DomainStoreError("FUTURE_NODE_REFUSED", n["id"])
        if n["id"] in seen_ids:
            raise DomainStoreError("DUPLICATE_NODE", n["id"])
        seen_ids.add(n["id"])
        normalized_nodes.append(dict(n))
    normalized_edges: list[dict[str, Any]] = []
    for e in edges:
        if not isinstance(e, Mapping) or e.get("source") not in seen_ids or e.get("target") not in seen_ids:
            raise DomainStoreError("DANGLING_EDGE")
        normalized_edges.append(dict(e))
    normalized_nodes.sort(key=lambda x: x["id"])
    normalized_edges.sort(key=lambda x: (x["source"], x["target"], str(x.get("kind", ""))))
    return {"as_of": as_of, "nodes": normalized_nodes, "edges": normalized_edges}


def publish_snapshot(store: Path, as_of: str, views: Mapping[str, Mapping[str, Any]]) -> str:
    """Publish immutable content-addressed snapshot; backfills never overwrite newer latest.json."""
    when_dt = parse_timestamp(as_of)
    if not views:
        raise DomainStoreError("VIEWS_REQUIRED")
    normalized = {name: validate_graph_snapshot(graph, as_of) for name, graph in views.items()}
    encoded = canonical_encode(normalized)
    key = digest_bytes(encoded)

    hist_file = store / "history" / f"{key}.json"
    if not hist_file.exists():
        atomic_write_bytes(hist_file, encoded)
    if digest_bytes(hist_file.read_bytes()) != key:
        raise DomainStoreError("HISTORY_CORRUPTION", key)

    date_file = store / "dates" / f"{key}.txt"
    if not date_file.exists():
        atomic_write_bytes(date_file, as_of.encode("utf-8"))

    latest_file = store / "latest.json"
    should_advance = True
    if latest_file.is_file():
        current = json.loads(latest_file.read_text(encoding="utf-8"))
        if parse_timestamp(current["as_of"]) > when_dt:
            should_advance = False
    if should_advance:
        atomic_write_bytes(latest_file, canonical_encode({"as_of": as_of, "version": key}))
    return key


def project_view(store: Path, view_name: str, version: str | None = None) -> dict[str, Any]:
    if version is None:
        latest_file = store / "latest.json"
        if not latest_file.is_file():
            raise DomainStoreError("STORE_EMPTY")
        key = json.loads(latest_file.read_text(encoding="utf-8"))["version"]
    else:
        key = version
    if not SHA64_RE.fullmatch(key):
        raise DomainStoreError("VERSION_INVALID", key)
    hist_file = store / "history" / f"{key}.json"
    if not hist_file.is_file():
        raise DomainStoreError("VERSION_ABSENT", key)
    raw = hist_file.read_bytes()
    if digest_bytes(raw) != key:
        raise DomainStoreError("HISTORY_CORRUPTION", key)
    bundle = json.loads(raw.decode("utf-8"))
    if view_name not in bundle:
        raise DomainStoreError("VIEW_UNKNOWN", view_name)
    out = dict(bundle[view_name])
    out["version"] = key
    out["history_count"] = sum(1 for p in (store / "history").glob("*.json") if SHA64_RE.fullmatch(p.stem))
    return out


def check_loopback_host_header(host_header: str | None, port: int) -> bool:
    return host_header in (f"127.0.0.1:{int(port)}", f"localhost:{int(port)}")


def check_foreign_host_pid_record(
    record: Mapping[str, Any] | None,
    *,
    current_host: str,
    current_platform: str,
) -> dict[str, Any]:
    """Preserve PID records belonging to another host/platform instead of overwriting or killing."""
    if not record:
        return {"status": "absent", "owned": False}
    rec_host = record.get("host_name")
    rec_plat = record.get("platform")
    if not rec_host or not rec_plat:
        raise DomainStoreError("FOREIGN_HOST_PID_RECORD", "missing host/platform binding")
    if str(rec_host).casefold() != current_host.casefold() or str(rec_plat).casefold() != current_platform.casefold():
        raise DomainStoreError("FOREIGN_HOST_PID_RECORD", f"record belongs to {rec_host}/{rec_plat}")
    return {"status": "local_owned", "owned": True, "pid": record.get("pid")}


def validate_pre_action_receipt_gate(
    receipt: Mapping[str, Any],
    *,
    passing_verdicts: Sequence[str],
    hard_block_verdict: str = "HOLD_REGIME_CHANGE",
    now_utc: datetime,
    max_age_minutes: int = 30,
    max_future_skew_minutes: int = 2,
) -> dict[str, Any]:
    """Fail-closed pre-action gate verification with freshness window and hard-block precedence."""
    if receipt.get("gate_pass") is not True:
        raise DomainStoreError("RECEIPT_GATE_FAILED", "literal gate_pass=true required")
    verdict = str(receipt.get("overall_verdict") or "")
    if verdict == hard_block_verdict:
        raise DomainStoreError("RECEIPT_HARD_BLOCKED", verdict)
    if verdict not in set(passing_verdicts):
        raise DomainStoreError("RECEIPT_VERDICT_UNACCEPTED", verdict)
    gen_raw = receipt.get("generated_at")
    if not isinstance(gen_raw, str) or not gen_raw.strip():
        raise DomainStoreError("RECEIPT_TIMESTAMP_MISSING")
    gen_dt = parse_timestamp(gen_raw)
    if gen_dt.tzinfo is None:
        raise DomainStoreError("RECEIPT_TIMESTAMP_NAIVE")
    age_s = (now_utc - gen_dt).total_seconds()
    if age_s > max_age_minutes * 60:
        raise DomainStoreError("RECEIPT_STALE", f"age_s={int(age_s)}")
    if age_s < -(max_future_skew_minutes * 60):
        raise DomainStoreError("RECEIPT_FUTURE_SKEW", f"age_s={int(age_s)}")
    return {"ok": True, "overall_verdict": verdict, "age_seconds": round(age_s, 2)}
