# SPDX-License-Identifier: Apache-2.0
"""All-aspect-agnostic, multi-runtime mirror-parity learning persistence CLI for Patchwork-OS."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config
from . import pattern_extract

VALID_CLASSES = frozenset({"rule", "skill", "pattern_doc", "config_gate"})
VALID_DISPOSITIONS = frozenset({"eliminate", "automate", "delegate", "defer"})
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class LearnEngineRefusal(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _sha256(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def load_config(
    config_json: str | Path | Mapping[str, Any] | None,
    input_json: str | Path | Mapping[str, Any] | None = None,
    set_pairs: Sequence[str] | None = None,
) -> dict[str, Any]:
    if config_json is None:
        raise LearnEngineRefusal("CONFIG_REQUIRED", "--config-json is mandatory")
    return resolve_locked_config(
        config_json,
        input_json,
        set_pairs,
        expected_kind="pwos-learn-config",
        allow_new_top_keys=("proposal_id", "candidates", "pattern_extract_input", "level_up_items"),
    )


def _run_pattern_extract_feedforward(cfg: Mapping[str, Any]) -> dict[str, Any] | None:
    """Optionally run pwos pattern-extract to bind closed-loop feedforward evidence."""
    pe_input = cfg.get("pattern_extract_input")
    if not isinstance(pe_input, Mapping) or not (pe_input.get("samples") or pe_input.get("map_nodes")):
        return None
    loop_cfg = cfg.get("pattern_extract_loop") or {}
    if loop_cfg.get("enabled") is False:
        return None
    pe_cfg_path = pe_input.get("config_path") or loop_cfg.get("config_path")
    if not pe_cfg_path:
        raise LearnEngineRefusal("PATTERN_EXTRACT_CONFIG_REQUIRED", "missing pattern_extract_loop.config_path")
    pe_path = Path(str(pe_cfg_path))
    if not pe_path.is_absolute():
        pe_path = (Path(__file__).resolve().parents[2] / pe_path).resolve()
    override_payload = {k: v for k, v in pe_input.items() if k not in ("config_path", "set_pairs")}
    set_pairs = list(pe_input.get("set_pairs") or ())
    pe_cfg = pattern_extract.load_config(pe_path, override_payload, set_pairs)
    extracted = pattern_extract.extract_patterns(pe_cfg)
    top_k = max(1, int(loop_cfg.get("feedforward_top_k", 3)))
    return {
        "domain": extracted["domain"],
        "backend": extracted["backend"],
        "total_items": extracted["total_items"],
        "ingest_delta": extracted["ingest_delta"],
        "top_attention_features": extracted["top_attention_features"][:top_k],
        "archetypes": extracted["archetypes"][:top_k],
        "cross_map_bridges_count": len(extracted.get("cross_map_bridges") or ()),
        "feedforward_sha256": _sha256(extracted),
    }


def evaluate_level_up(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Triage work into eliminate/automate/delegate/defer and emit bounded improvement candidates."""
    contract = cfg.get("level_up_contract") or {}
    allowed = frozenset(str(x).lower() for x in (contract.get("allowed_dispositions") or VALID_DISPOSITIONS))
    max_candidates = int(contract.get("max_candidates", 3))
    items = cfg.get("level_up_items")
    if not isinstance(items, list) or not items:
        raise LearnEngineRefusal("LEVEL_UP_ITEMS_REQUIRED", "provide a non-empty level_up_items list via --input-json")

    feedforward = _run_pattern_extract_feedforward(cfg)
    violations: list[dict[str, str]] = []
    if contract.get("require_pattern_extract_binding") and feedforward is None:
        violations.append({"item_id": "*", "code": "PATTERN_EXTRACT_BINDING_REQUIRED", "detail": "supply pattern_extract_input"})
    if len(items) > max_candidates:
        violations.append({"item_id": "*", "code": "LEVEL_UP_OVER_CAP", "detail": f"{len(items)} > {max_candidates}"})

    normalized: list[dict[str, Any]] = []
    for raw in items:
        iid = str(raw.get("id", "")).strip()
        disp = str(raw.get("disposition", "")).strip().lower()
        target = str(raw.get("target_surface", "")).strip()
        rationale = str(raw.get("rationale", "")).strip()
        ev = list(raw.get("evidence_ids") or ())
        if not iid or disp not in allowed:
            raise LearnEngineRefusal("LEVEL_UP_ITEM_INVALID", f"{iid!r}/{disp!r}")
        if not ev:
            violations.append({"item_id": iid, "code": "EVIDENCE_ID_REQUIRED", "detail": "missing evidence_ids"})
        normalized.append({
            "id": iid,
            "disposition": disp,
            "target_surface": target,
            "rationale": rationale,
            "evidence_ids": ev,
            "long_term_roi_rank": int(raw.get("long_term_roi_rank", len(normalized) + 1)),
        })
    normalized.sort(key=lambda r: (r["long_term_roi_rank"], r["id"]))
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "kind": "pwos-level-up-receipt",
        "max_candidates": max_candidates,
        "mutations_performed": False,
        "status": "ready_for_approval" if not violations else "refused",
        "violations": violations,
        "candidates": normalized,
        "pattern_extract_feedforward": feedforward,
    }
    receipt["level_up_sha256"] = _sha256(receipt)
    return receipt


def evaluate_proposal(cfg: Mapping[str, Any]) -> dict[str, Any]:
    proposal_id = str(cfg.get("proposal_id") or "default-proposal").strip()
    if not ID_RE.fullmatch(proposal_id):
        raise LearnEngineRefusal("PROPOSAL_ID_INVALID", proposal_id)
    candidates = cfg.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise LearnEngineRefusal("CANDIDATES_REQUIRED", "provide a non-empty candidates list via --input-json")

    max_rule = int(cfg["max_rule_bytes"])
    max_skill = int(cfg["max_skill_md_bytes"])
    forbidden_idx = {x.upper() for x in (cfg.get("forbidden_index_filenames") or ())}
    forbidden_ssot = [x.lower() for x in (cfg.get("forbidden_ssot_tokens") or ())]
    forbidden_fm = list(cfg.get("forbidden_frontmatter_keys_for_parity") or ())

    violations: list[dict[str, str]] = []
    compact: list[dict[str, Any]] = []
    for raw in candidates:
        cid = str(raw.get("id", "")).strip()
        kind = str(raw.get("kind", "")).strip().lower()
        if not cid or kind not in VALID_CLASSES:
            raise LearnEngineRefusal("CANDIDATE_INVALID", f"{cid!r}/{kind!r}")
        target = str(raw.get("target_path") or cfg["classification_rubric"][kind]["destination"]).replace("\\", "/")
        content = str(raw.get("content", ""))
        summary = str(raw.get("summary", ""))
        evidence = list(raw.get("evidence_ids") or ())
        content_bytes = content.encode("utf-8")

        if cfg.get("forbid_direct_index_edit", True) and PurePosixPath(target).name.upper() in forbidden_idx:
            violations.append({"candidate_id": cid, "code": "INDEX_DIRECT_EDIT_FORBIDDEN", "detail": target})
        combined = (target + "\n" + summary + "\n" + content).lower()
        for tok in forbidden_ssot:
            if tok in combined:
                violations.append({"candidate_id": cid, "code": "RUNTIME_SPECIFIC_SSOT_FORBIDDEN", "detail": tok})
        if kind == "rule" and len(content_bytes) > max_rule:
            violations.append({"candidate_id": cid, "code": "PROJECTION_OVER_BUDGET", "detail": f"{len(content_bytes)} > {max_rule}"})
        if kind == "skill" and len(content_bytes) > max_skill:
            violations.append({"candidate_id": cid, "code": "SKILL_OVER_BUDGET", "detail": f"{len(content_bytes)} > {max_skill}"})
        fm = raw.get("frontmatter") or {}
        if any(fm.get(k) is True for k in forbidden_fm) or re.search(r"(?im)^\s*disable-model-invocation\s*:\s*true\s*$", content):
            violations.append({"candidate_id": cid, "code": "FRONTMATTER_VANISH_HAZARD", "detail": "non-portable frontmatter"})
        if not evidence:
            violations.append({"candidate_id": cid, "code": "EVIDENCE_ID_REQUIRED", "detail": "missing evidence_ids"})

        compact.append({
            "id": cid,
            "kind": kind,
            "target_path": target,
            "summary": summary,
            "evidence_ids": evidence,
            "content_bytes": len(content_bytes),
            "content_sha256": "sha256:" + hashlib.sha256(content_bytes).hexdigest(),
        })

    feedforward = _run_pattern_extract_feedforward(cfg)
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "kind": "pwos-learn-proposal-receipt",
        "proposal_id": proposal_id,
        "runtimes": list(cfg["runtimes"]),
        "require_explicit_approval": bool(cfg["require_explicit_approval"]),
        "mutations_performed": False,
        "status": "ready_for_approval" if not violations else "refused",
        "violations": violations,
        "candidates": compact,
        "pattern_extract_feedforward": feedforward,
    }
    receipt["proposal_sha256"] = _sha256(receipt)
    return receipt


def verify_approval(proposal: Mapping[str, Any], approval: Mapping[str, Any] | None) -> dict[str, Any]:
    if proposal.get("status") != "ready_for_approval" or proposal.get("violations"):
        raise LearnEngineRefusal("PROPOSAL_NOT_READY", "proposal has violations")
    expected = str(proposal.get("proposal_sha256", ""))
    body = {k: v for k, v in proposal.items() if k != "proposal_sha256"}
    if not SHA256_RE.fullmatch(expected) or _sha256(body) != expected:
        raise LearnEngineRefusal("PROPOSAL_DIGEST_TAMPERED", expected)
    if approval is None:
        raise LearnEngineRefusal("APPROVAL_RECEIPT_REQUIRED", "approval receipt is required")
    if approval.get("approved") is not True:
        raise LearnEngineRefusal("APPROVAL_NOT_GRANTED", "approved must be true")
    if str(approval.get("proposal_sha256", "")) != expected:
        raise LearnEngineRefusal("APPROVAL_DIGEST_MISMATCH", "digest mismatch")
    if not str(approval.get("approved_by", "")).strip():
        raise LearnEngineRefusal("APPROVER_REQUIRED", "approved_by is required")
    return {"ok": True, "proposal_id": proposal["proposal_id"], "proposal_sha256": expected, "apply_authorized": True}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos learn", description="Cross-runtime mirror-parity learning persistence CLI.")
    add_three_layer_cli_arguments(parser)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("contract")
    sub.add_parser("propose")
    sub.add_parser("level-up")
    p_app = sub.add_parser("verify-approval")
    p_app.add_argument("--proposal", required=True)
    p_app.add_argument("--approval", default=None)

    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config_json, args.input_json, args.manual_set)
        if args.cmd == "contract":
            print(json.dumps({
                "ok": True,
                "kind": cfg["kind"],
                "runtimes": cfg["runtimes"],
                "max_rule_bytes": cfg["max_rule_bytes"],
                "max_skill_md_bytes": cfg["max_skill_md_bytes"],
                "security_locked_keys": cfg["security_locked_keys"],
                "pattern_extract_loop": cfg.get("pattern_extract_loop"),
                "level_up_contract": cfg.get("level_up_contract"),
                "provenance": cfg.get("_config_provenance"),
            }, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "propose":
            rec = evaluate_proposal(cfg)
            print(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0 if not rec["violations"] else 2
        if args.cmd == "level-up":
            rec = evaluate_level_up(cfg)
            print(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0 if not rec["violations"] else 2
        if args.cmd == "verify-approval":
            prop = json.loads(Path(args.proposal).read_text(encoding="utf-8"))
            appr = json.loads(Path(args.approval).read_text(encoding="utf-8")) if args.approval else None
            print(json.dumps(verify_approval(prop, appr), ensure_ascii=False, indent=2))
            return 0
    except (ConfigRefusal, LearnEngineRefusal) as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "code": "LEARN_ENGINE_ERROR", "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
