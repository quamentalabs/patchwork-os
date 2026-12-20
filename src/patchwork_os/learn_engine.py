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

VALID_CLASSES = frozenset({"rule", "skill", "pattern_doc", "config_gate"})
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
        allow_new_top_keys=("proposal_id", "candidates"),
    )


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
                "provenance": cfg.get("_config_provenance"),
            }, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "propose":
            rec = evaluate_proposal(cfg)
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
