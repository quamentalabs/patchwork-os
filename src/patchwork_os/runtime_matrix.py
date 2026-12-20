# SPDX-License-Identifier: Apache-2.0
"""Runtime-agnostic customization matrix validation and projection byte-budget gate.

Keeps instruction projections within the smallest active runtime truncation ceiling
so trailing rules are never silently clipped on narrower host runtimes.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional


REQUIRED_RUNTIME_FIELDS = (
    "os_supported",
    "user_rule_path",
    "repo_rule_path",
    "skill_root",
    "max_rule_file_bytes",
    "max_skill_md_bytes",
    "allowed_frontmatter_keys",
    "disable_model_invocation_safe",
    "supports_at_import",
)


def load_runtime_customization_matrix(path: Path) -> Dict[str, Any]:
    """Load and structurally validate a runtime-customization-matrix JSON document."""
    raw = Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("kind") != "pwos-runtime-customization-matrix":
        raise ValueError("MATRIX_KIND_INVALID")
    policy = data.get("ssot_policy")
    if not isinstance(policy, dict):
        raise ValueError("MATRIX_POLICY_MISSING")
    runtimes = data.get("runtimes")
    if not isinstance(runtimes, dict) or not runtimes:
        raise ValueError("MATRIX_RUNTIMES_EMPTY")

    caps: List[int] = []
    for rt_id, meta in runtimes.items():
        if not isinstance(meta, dict):
            raise ValueError(f"MATRIX_RUNTIME_INVALID:{rt_id}")
        for field in REQUIRED_RUNTIME_FIELDS:
            if field not in meta:
                raise ValueError(f"MATRIX_RUNTIME_MISSING_FIELD:{rt_id}:{field}")
        cap = meta["max_rule_file_bytes"]
        if isinstance(cap, bool) or not isinstance(cap, int) or cap <= 0:
            raise ValueError(f"MATRIX_RUNTIME_BAD_CAP:{rt_id}:{cap!r}")
        caps.append(cap)

    common = policy.get("common_denominator_rule_bytes")
    if isinstance(common, bool) or not isinstance(common, int) or common <= 0:
        raise ValueError("MATRIX_BAD_COMMON_DENOMINATOR")
    if common > min(caps):
        raise ValueError(
            f"MATRIX_COMMON_DENOMINATOR_EXCEEDS_MIN_RUNTIME:{common}>{min(caps)}"
        )
    return data


def check_projection_byte_budget(
    rendered_text: str,
    *,
    max_bytes: int,
    runtime_id: str,
) -> Dict[str, Any]:
    """Fail-closed UTF-8 byte budget check for a rendered runtime instruction block."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError(f"INVALID_MAX_BYTES:{max_bytes!r}")
    actual_bytes = len(rendered_text.encode("utf-8"))
    ok = actual_bytes <= max_bytes
    return {
        "ok": ok,
        "runtime_id": runtime_id,
        "actual_bytes": actual_bytes,
        "max_bytes": max_bytes,
        "code": "OK" if ok else "PROJECTION_OVER_BUDGET",
    }


def check_frontmatter_portability(
    frontmatter_keys: Mapping[str, Any],
    matrix: Mapping[str, Any],
) -> Dict[str, Any]:
    """Check whether skill frontmatter keys degrade safely across all declared runtimes."""
    runtimes = matrix.get("runtimes", {})
    findings: List[str] = []
    if frontmatter_keys.get("disable-model-invocation") is True:
        unsafe = sorted(
            rt_id
            for rt_id, meta in runtimes.items()
            if isinstance(meta, Mapping) and not meta.get("disable_model_invocation_safe", False)
        )
        if unsafe:
            findings.append(
                "FRONTMATTER_VANISH_HAZARD:disable-model-invocation:" + ",".join(unsafe)
            )
    return {
        "ok": not findings,
        "findings": findings,
    }
