# SPDX-License-Identifier: Apache-2.0
"""Clean-room Cockpit v2 runtime contracts and validators for Patchwork-OS.

Covers:
  - Sidecar panel layout and Escape ownership contract (Domain b)
  - xterm.js dynamic resize and Read-Only Drive lease key-chunking contract (Domain c)
  - Restricted Launch panel validator (`family x model x effort x workspace x permission`) with ssot-ro + bypass refusal (Domain c)
  - Pull-only Inter-Session Bus hash-chained envelope (Domain d)
  - ML-4 SHA-256 Artifact manifest and round-trip verification (Domain d)
  - Event-driven monotonic Decision stream contract (Domain d)
  - Deploy v3 M1-M11 cross-family adversarial response validator (Domain e)
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath
from typing import Any, Mapping, Sequence

CUSTOM_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
HEX_REV_RE = re.compile(r"^[0-9a-f]{7,64}$")
FILE_LINE_RE = re.compile(r"[\w./\\-]+\.[\w-]+:(?:L)?[1-9]\d*\b")
CMD_EVIDENCE_RE = re.compile(r"(?:command|cmd)\s*:\s*([^\n]+?)\s*=>\s*(\S.*)", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"\b(?:TBD|TODO)\b|<\s*fill(?:\s+me)?\s*>", re.IGNORECASE)

VALID_WORKSPACES = frozenset({"worktree", "ssot-ro", "default"})
VALID_PERMISSIONS = frozenset({"standard", "workspace_auto", "bypass"})
DEPLOY_V3_ROLES = ("composer_family", "validator_family", "synthesizer_family")
DEPLOY_V3_METHODS = tuple(f"M{i}" for i in range(2, 12))
DEPLOY_V3_EVIDENCE_METHODS = ("M7", "M8", "M9", "M11")
DEPLOY_V3_GROUPS = {
    "3xPR": ("Plan", "Purpose", "Procedure", "Reason", "Reference", "Result"),
    "FRR": ("Forward", "Reverse", "Roundtrip"),
    "Field guide": (
        "kk", "ku", "uk", "uu", "no-tradeoff", "synergistic assimilation",
        "counterpart limit coverage", "RuntimeAcceptance", "LearningAcceptance",
    ),
}


class ContractRefusal(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def should_escape_collapse_sidecar(
    *,
    side_expanded: bool,
    quarry_elevated: bool,
    active_tag: str,
    inside_terminal: bool,
    is_content_editable: bool = False,
) -> bool:
    """Escape lowers Quarry first; never steals Escape from inputs or xterm.js terminal focus."""
    if not side_expanded or quarry_elevated:
        return False
    if is_content_editable or inside_terminal:
        return False
    if active_tag.lower() in ("input", "textarea", "select"):
        return False
    return True


def propose_terminal_size(
    width_px: int,
    height_px: int,
    char_ratio: float,
    font_px: int,
    *,
    min_cols: int = 20,
    max_cols: int = 400,
    min_rows: int = 5,
    max_rows: int = 200,
    line_height: float = 1.2,
) -> dict[str, int]:
    """Compute clamped cols x rows for cockpit-owned launched panes only."""
    if width_px <= 0 or height_px <= 0 or char_ratio <= 0 or font_px <= 0:
        raise ContractRefusal("TERMINAL_GEOMETRY_INVALID", "dimensions must be positive")
    raw_cols = int(width_px / (font_px * char_ratio))
    raw_rows = int(height_px / (font_px * line_height))
    return {
        "cols": max(min_cols, min(max_cols, raw_cols)),
        "rows": max(min_rows, min(max_rows, raw_rows)),
    }


def next_key_batch(pending: str, max_bytes: int = 4096) -> str:
    """Slice text into UTF-8-safe batches where Enter ('\\r') ALWAYS travels alone."""
    if not pending:
        return ""
    cut = pending.find("\r")
    chunk = pending[:cut] if cut > 0 else ("\r" if cut == 0 else pending)
    used = 0
    out_chars: list[str] = []
    for ch in chunk:
        n = len(ch.encode("utf-8"))
        if used + n > max_bytes and out_chars:
            break
        used += n
        out_chars.append(ch)
    return "".join(out_chars)


def launch_capacity(*, max_sessions: int, live_sessions: int) -> dict[str, Any]:
    """Report observed session headroom. The counts do not grant launch authority."""
    if (type(max_sessions) is not int or max_sessions < 1
            or type(live_sessions) is not int or live_sessions < 0):
        raise ContractRefusal("LAUNCH_CAPACITY_INVALID")
    return {
        "max_sessions": max_sessions,
        "live_sessions": live_sessions,
        "available_slots": max(0, max_sessions - live_sessions),
        "can_launch": live_sessions < max_sessions,
    }


def validate_launch_request(
    req: Mapping[str, Any],
    catalog: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate `family x model x effort x workspace x permission` against server catalog."""
    families = catalog.get("families") or {}
    family = req.get("family")
    if not isinstance(family, str) or family not in families:
        raise ContractRefusal("FAMILY_UNSUPPORTED", str(family))
    spec = families[family]
    if not spec.get("enabled", True):
        raise ContractRefusal("FAMILY_DISABLED", family)

    custom = bool(req.get("custom", False))
    model = req.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ContractRefusal("MODEL_REQUIRED")
    if custom:
        if not spec.get("allow_custom_model", False):
            raise ContractRefusal("CUSTOM_MODEL_FORBIDDEN", family)
        if model.startswith("-") or len(model) > 128 or not CUSTOM_MODEL_RE.fullmatch(model):
            raise ContractRefusal("CUSTOM_MODEL_INVALID", model)
    elif model not in (spec.get("models") or []):
        raise ContractRefusal("MODEL_UNSUPPORTED", model)

    effort = req.get("effort")
    if effort not in (spec.get("efforts") or []):
        raise ContractRefusal("EFFORT_UNSUPPORTED", str(effort))

    workspace = req.get("workspace") or catalog.get("default_workspace", "worktree")
    if workspace not in VALID_WORKSPACES:
        raise ContractRefusal("WORKSPACE_INVALID", str(workspace))

    permission = req.get("permission") or "standard"
    if permission not in VALID_PERMISSIONS:
        raise ContractRefusal("PERMISSION_INVALID", str(permission))
    if permission not in (spec.get("permission_modes") or ["standard"]):
        raise ContractRefusal("PERMISSION_NOT_ALLOWED_FOR_FAMILY", f"{family}:{permission}")
    if workspace == "ssot-ro" and permission == "bypass":
        raise ContractRefusal("PERMISSION_REFUSED_ON_SSOT_RO", "bypass is forbidden on read-only workspace")

    return {
        "family": family,
        "model": model,
        "effort": effort,
        "custom": custom,
        "workspace": workspace,
        "permission": permission,
    }


def build_bus_envelope(
    *,
    seq: int,
    msg_id: str,
    from_session: str,
    to_session: str,
    kind: str,
    body: str,
    prev_sha256: str = "",
    max_body_bytes: int = 8192,
) -> dict[str, Any]:
    if kind not in ("request", "reply", "fyi"):
        raise ContractRefusal("BUS_KIND_INVALID", kind)
    raw_body = body.encode("utf-8")
    if not body.strip() or len(raw_body) > max_body_bytes:
        raise ContractRefusal("BUS_BODY_INVALID", f"bytes={len(raw_body)}")
    row = {
        "seq": int(seq),
        "id": msg_id,
        "from_session": from_session,
        "to_session": to_session,
        "kind": kind,
        "body": body,
        "prev_sha256": prev_sha256,
    }
    canonical = json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    row["sha256"] = sha256_bytes(canonical)
    return row


def build_ml4_manifest(
    *,
    run_id: str,
    producer_revision: str,
    files: Sequence[Mapping[str, str]],
    producer_session: str = "",
    title: str = "",
    summary: str = "",
) -> dict[str, Any]:
    if not RUN_ID_RE.fullmatch(run_id):
        raise ContractRefusal("RUN_ID_INVALID", run_id)
    if producer_revision != "unversioned" and not HEX_REV_RE.fullmatch(producer_revision):
        raise ContractRefusal("PRODUCER_REVISION_INVALID", producer_revision)
    if not files:
        raise ContractRefusal("ARTIFACT_FILES_REQUIRED")

    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in files:
        name = item.get("name", "")
        content = item.get("content", "")
        if not name or "\\" in name or ".." in PurePosixPath(name).parts or name.startswith("/") or name in seen:
            raise ContractRefusal("ARTIFACT_NAME_INVALID", name)
        seen.add(name)
        raw = content.encode("utf-8")
        entries.append({"path": name, "bytes": len(raw), "sha256": sha256_bytes(raw), "status": "ok"})

    manifest: dict[str, Any] = {
        "run_id": run_id,
        "producer_revision": producer_revision,
        "producer_session": producer_session,
        "title": title,
        "summary": summary,
        "files": entries,
    }
    encoded = (json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    manifest["manifest_sha256"] = sha256_bytes(encoded)
    return manifest


def verify_ml4_roundtrip(expected_manifest: Mapping[str, Any], observed_run: Mapping[str, Any]) -> dict[str, Any]:
    if observed_run.get("run_id") != expected_manifest.get("run_id"):
        raise ContractRefusal("ML4_VERIFY_MISSING", str(expected_manifest.get("run_id")))
    if observed_run.get("hash_mismatch") is True:
        raise ContractRefusal("ML4_VERIFY_HASH_MISMATCH", "server flagged hash_mismatch")
    if observed_run.get("producer_revision") != expected_manifest.get("producer_revision"):
        raise ContractRefusal("ML4_VERIFY_REVISION_MISMATCH")
    exp_hashes = {f["path"]: f["sha256"] for f in expected_manifest.get("files", [])}
    obs_hashes = {f["path"]: f["sha256"] for f in observed_run.get("files", []) if f.get("status") == "ok"}
    if exp_hashes != obs_hashes:
        raise ContractRefusal("ML4_VERIFY_HASH_MISMATCH", "file digests diverge")
    return {"verified": True, "run_id": observed_run["run_id"], "files_count": len(obs_hashes)}


def append_decision_row(
    chain: list[dict[str, Any]],
    *,
    kind: str,
    decision_id: str,
    actor: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    if kind not in ("artifact_verdict", "quarry_choice"):
        raise ContractRefusal("DECISION_KIND_INVALID", kind)
    if any(r.get("decision_id") == decision_id for r in chain):
        raise ContractRefusal("DECISION_DUPLICATE", decision_id)
    prev_sha = chain[-1]["sha256"] if chain else ""
    row = {
        "seq": len(chain) + 1,
        "kind": kind,
        "decision_id": decision_id,
        "actor": actor,
        "prev_sha256": prev_sha,
        **dict(payload),
    }
    row["sha256"] = sha256_bytes(json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    chain.append(row)
    return row


def validate_deploy_v3_response(
    response_text: str,
    *,
    allowed_families: Sequence[str],
    expected_revision: str,
) -> dict[str, Any]:
    """Validate clean-room M1 verbatim intent + M2-M11 + distinct families + empirical evidence."""
    violations: list[str] = []
    if PLACEHOLDER_RE.search(response_text):
        violations.append("PLACEHOLDER")
    lines = response_text.replace("\r\n", "\n").splitlines()
    m1_hdr = "## M1 Operator verbatim intent"
    notes_hdr = "## AI notes"
    if m1_hdr not in lines or notes_hdr not in lines:
        raise ContractRefusal("M1_SECTION_MISSING", "Both M1 verbatim intent and AI notes headers are required")
    intent = "\n".join(lines[lines.index(m1_hdr) + 1:lines.index(notes_hdr)]).strip()
    notes = "\n".join(lines[lines.index(notes_hdr) + 1:])
    if len(intent) < 4:
        violations.append("M1_INTENT_REQUIRED")

    fields: dict[str, str] = {}
    for ln in notes.splitlines():
        lbl, sep, val = ln.strip().lstrip("- ").partition(":")
        if sep and lbl.strip():
            fields[lbl.strip()] = val.strip()

    fam_vals = [fields.get(r, "") for r in DEPLOY_V3_ROLES]
    if any(not f or f not in allowed_families for f in fam_vals):
        violations.append("FAMILY_INVALID")
    elif len({f.casefold() for f in fam_vals}) != len(DEPLOY_V3_ROLES):
        violations.append("DISTINCT_FAMILIES_REQUIRED")

    if fields.get("revision") != expected_revision or expected_revision not in fields.get("M10", ""):
        violations.append("REVISION_MISMATCH")

    for m in DEPLOY_V3_METHODS:
        if len(fields.get(m, "")) < 4:
            violations.append(f"FIELD_REQUIRED:{m}")
    for m in DEPLOY_V3_EVIDENCE_METHODS:
        val = fields.get(m, "")
        has_ev = bool(FILE_LINE_RE.search(val) or CMD_EVIDENCE_RE.search(val) or "not_run:" in val.lower())
        if not has_ev:
            violations.append(f"EVIDENCE_REQUIRED:{m}")

    for keys in DEPLOY_V3_GROUPS.values():
        for k in keys:
            if len(fields.get(k, "")) < 4:
                violations.append(f"FIELD_REQUIRED:{k}")

    if violations:
        raise ContractRefusal("DEPLOY_V3_VALIDATION_FAILED", ", ".join(dict.fromkeys(violations)))
    return {
        "ok": True,
        "revision": fields["revision"],
        "families": {r: fields[r] for r in DEPLOY_V3_ROLES},
        "response_sha256": sha256_bytes(response_text.encode("utf-8")),
    }
