# SPDX-License-Identifier: Apache-2.0
"""Dispatch-plan and completion-contract utilities for Patchwork-OS.

Plans describe runtime and child-result lease paths; they do not launch seats,
acquire leases or locks, or authenticate results. There is no runnable dispatcher
CLI in this module. Hashes describe bytes rather than signatures or approval.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence
import uuid

from .hub_spoke_gate import resolve_canonical_three_tier_models

SUPPORTED_DEPLOY_RUNTIMES: tuple[str, ...] = ("cc", "codex", "agy", "muse", "kiro", "custom_cli")
SUPPORTED_DEPLOY_SURFACES: tuple[str, ...] = ("cli", "ide", "desktop_app")
SUPPORTED_EFFORT_LEVELS: tuple[str, ...] = ("max", "xhigh", "high", "medium", "low")


def verify_parent_child_lease_isolation(
    *,
    owner_session: str,
    parent_claimed_paths: Sequence[str],
) -> Dict[str, Any]:
    """Verify that the parent `owner_session` does not claim child result lease prefixes.

    In `--inter-cli`, each child seat claims `.scratch/session-state/<owner_session>/tasks/<run_id>/...`.
    If the parent claims `.scratch/session-state/<owner_session>` or `.../tasks`, child acquisition
    fails with `RESULT_LEASE_REFUSED`.
    """
    owner = owner_session.strip()
    if not owner:
        raise ValueError("owner_session must be non-empty")

    forbidden_exact_or_prefix = (
        f".scratch/session-state/{owner}",
        f".scratch/session-state/{owner}/tasks",
    )
    violations: List[str] = []
    for raw_path in parent_claimed_paths:
        norm = str(raw_path).replace("\\", "/").rstrip("/")
        for forbidden in forbidden_exact_or_prefix:
            if norm.endswith(forbidden) or f"{forbidden}/" in norm:
                violations.append(raw_path)
                break

    return {
        "valid": len(violations) == 0,
        "owner_session": owner,
        "violations": violations,
        "reason": "OK" if not violations else "RESULT_LEASE_REFUSED:ParentClaimedChildTasksPrefix",
    }


def plan_inter_cli_dispatch(
    *,
    owner_session: str,
    run_id: str,
    target_runtime: str,
    task_path: Path,
    workspace_root: Path,
    persona_path: Optional[Path] = None,
    skill_name: Optional[str] = None,
    model_override: Optional[str] = None,
    cognitive_stage: Optional[str] = None,
    tier_index: int = 0,
    effort: str = "xhigh",
    surface: str = "cli",
    host: str = "agnostic",
    dry_run: bool = True,
    registry_path: Optional[Path] = None,
    allowed_runtimes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Describe a dispatch plan; only dry_run=True is supported.

    launch_argv is a descriptive compatibility template, not an executable CLI.
    No process, lease, lock, run directory or result directory is created.
    """
    if dry_run is not True:
        raise NotImplementedError(
            "plan_inter_cli_dispatch supports dry_run=True only; "
            "live execution is not implemented"
        )
    runtime = target_runtime.strip().lower()
    valid_runtimes = (
        tuple(r.strip().lower() for r in allowed_runtimes if r and r.strip())
        if allowed_runtimes is not None
        else SUPPORTED_DEPLOY_RUNTIMES
    )
    if runtime not in valid_runtimes:
        raise ValueError(f"Unsupported target_runtime: {target_runtime!r}")
    if surface not in SUPPORTED_DEPLOY_SURFACES:
        raise ValueError(f"Unsupported surface: {surface!r}")
    if effort not in SUPPORTED_EFFORT_LEVELS:
        raise ValueError(f"Unsupported effort level: {effort!r}")
    if not owner_session.strip() or not run_id.strip():
        raise ValueError("owner_session and run_id must be non-empty")

    ws_root = Path(workspace_root).resolve()
    t_path = Path(task_path).resolve()
    if not t_path.exists():
        raise FileNotFoundError(f"task_path does not exist: {t_path}")
    if not t_path.is_file():
        raise ValueError(f"task_path must be a regular file: {t_path}")
    task_bytes = t_path.read_bytes()
    task_sha256 = hashlib.sha256(task_bytes).hexdigest()

    if model_override and model_override.strip() and model_override.strip() != "default":
        resolved_model = model_override.strip()
    else:
        models_3tier = resolve_canonical_three_tier_models(
            cognitive_stage=cognitive_stage,
            registry_path=registry_path,
        )
        if runtime in models_3tier and models_3tier[runtime].get("selected_models"):
            selected_list = models_3tier[runtime]["selected_models"]
            clamped_idx = max(0, min(tier_index, len(selected_list) - 1))
            resolved_model = selected_list[clamped_idx]
        else:
            raise ValueError(
                f"model_override is required for adapter {runtime!r} without a built-in tier catalog"
            )

    child_session = f"child-{uuid.uuid5(uuid.NAMESPACE_DNS, f'{owner_session}:{run_id}')}"
    result_dir = ws_root / ".scratch" / "session-state" / owner_session / "tasks" / run_id
    run_dir = ws_root / ".scratch" / "deploy2" / owner_session / "runs" / run_id

    notes: List[str] = []
    if skill_name and skill_name.strip():
        notes.append(f"SKILL_BY_POINTER:{skill_name.strip()}")

    prompt_payload = json.dumps(
        {
            "run_id": run_id,
            "target": runtime,
            "model": resolved_model,
            "effort": effort,
            "surface": surface,
            "task_sha256": task_sha256,
            "persona_path": persona_path.as_posix() if persona_path else None,
            "skill": skill_name,
        },
        sort_keys=True,
    )
    first_prompt_sha256 = hashlib.sha256(prompt_payload.encode("utf-8")).hexdigest()

    argv: List[str] = [
        "python",
        "-X",
        "utf8",
        "-B",
        "-m",
        "patchwork_os.deploy_cli",
        "run",
        "--inter-cli",
        "--owner-session",
        owner_session,
        "--repo-root",
        ws_root.as_posix(),
        "--target",
        runtime,
        "--model",
        resolved_model,
        "--effort",
        effort,
        "--surface",
        surface,
        "--task",
        t_path.as_posix(),
        "--workspace",
        ws_root.as_posix(),
        "--run-id",
        run_id,
    ]
    if persona_path is not None:
        argv.extend(["--persona", Path(persona_path).resolve().as_posix()])
    if skill_name:
        argv.extend(["--skill", skill_name])
    if dry_run:
        argv.append("--dry-run")

    return {
        "kind": "deploy2-cli-plan",
        "execution_supported": False,
        "command": "run",
        "dry_run": dry_run,
        "host": host,
        "surface": surface,
        "run_id": run_id,
        "owner_session": owner_session,
        "child_session": child_session,
        "target": runtime,
        "model": resolved_model,
        "effort": effort,
        "persona_path": Path(persona_path).resolve().as_posix() if persona_path else None,
        "skill": skill_name,
        "notes": notes,
        "task": {
            "path": t_path.as_posix(),
            "sha256": task_sha256,
        },
        "first_prompt": {
            "sha256": first_prompt_sha256,
        },
        "first_prompt_sha256": first_prompt_sha256,
        "run_dir": run_dir.as_posix(),
        "result_dir": result_dir.as_posix(),
        "result_lease": {
            "child_session": child_session,
            "claimed_paths": [
                (result_dir / "task_result.md").as_posix(),
                (result_dir / "done.json").as_posix(),
            ],
        },
        "answer_contract_required": True,
        "launch_argv": argv,
        "runtime_acceptance": "not_run",
    }


def verify_inter_cli_completion_contract(
    *,
    result_dir: Path,
    preimage_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """Check recorded SHA-256 consistency, status and optional preimage change.

    A valid result is not a signature, sender authentication, native execution
    observation, authority grant or independent approval.
    """
    r_dir = Path(result_dir).resolve()
    done_path = r_dir / "done.json"
    answer_path = r_dir / "task_result.md"

    if not done_path.is_file():
        return {"valid": False, "reason": "DONE_ABSENT"}
    if not answer_path.is_file():
        return {"valid": False, "reason": "TASK_RESULT_ABSENT"}

    try:
        done_data = json.loads(done_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"valid": False, "reason": "DONE_MALFORMED"}

    if done_data.get("status") != "completed":
        return {"valid": False, "reason": "STATUS_NOT_COMPLETED"}

    answer_bytes = answer_path.read_bytes()
    actual_sha = f"sha256:{hashlib.sha256(answer_bytes).hexdigest()}"
    if preimage_sha256 and actual_sha == preimage_sha256:
        return {"valid": False, "reason": "ANSWER_UNEDITED_PREIMAGE"}

    artifacts = done_data.get("artifacts", [])
    matched_artifact = any(
        isinstance(a, Mapping)
        and str(a.get("path", "")).endswith("task_result.md")
        and a.get("sha256") in {actual_sha, actual_sha.removeprefix("sha256:")}
        for a in artifacts
    )
    if not matched_artifact:
        return {"valid": False, "reason": "ARTIFACT_SHA256_MISMATCH"}

    return {
        "valid": True,
        "reason": "VERIFIED",
        "answer_path": answer_path.as_posix(),
        "answer_sha256": actual_sha,
        "size_bytes": len(answer_bytes),
    }


def verify_cross_family_capability_routing(
    assignments: Mapping[str, Mapping[str, Any]],
    *,
    require_distinct_composer_validator: bool = True,
) -> Dict[str, Any]:
    """Evaluate role-separation independence by model_family rather than CLI binary count.

    A host with 1 or 2 CLI adapters can still achieve full cross-family verification when
    a multi-provider adapter exposes distinct model families for composer, validator,
    and synthesizer roles. Conversely, when fewer distinct model families are available,
    this check reports the exact degradation grade rather than fabricating separation.
    """
    if not assignments:
        return {
            "valid": False,
            "code": "ASSIGNMENTS_EMPTY",
            "cross_family_verified": False,
            "coverage_grade": "unconfigured",
            "distinct_adapters": 0,
            "distinct_families": 0,
            "roles": {},
        }

    normalized: Dict[str, Dict[str, str]] = {}
    for role, entry in assignments.items():
        r_key = str(role).strip().lower()
        if not r_key or not isinstance(entry, Mapping):
            return {
                "valid": False,
                "code": f"ROLE_ENTRY_INVALID:{role}",
                "cross_family_verified": False,
                "coverage_grade": "invalid",
                "distinct_adapters": 0,
                "distinct_families": 0,
                "roles": {},
            }
        adapter_id = str(entry.get("adapter_id", "")).strip().lower()
        model_family = str(entry.get("model_family", "")).strip().lower()
        model_id = str(entry.get("model_id", "")).strip()
        if not adapter_id or not model_family or not model_id:
            return {
                "valid": False,
                "code": f"ROLE_FIELDS_INCOMPLETE:{r_key}",
                "cross_family_verified": False,
                "coverage_grade": "invalid",
                "distinct_adapters": 0,
                "distinct_families": 0,
                "roles": {},
            }
        normalized[r_key] = {
            "adapter_id": adapter_id,
            "model_family": model_family,
            "model_id": model_id,
        }

    comp = normalized.get("composer")
    val = normalized.get("validator")
    if require_distinct_composer_validator and comp and val:
        same_family = comp["model_family"] == val["model_family"]
        same_tuple = (
            comp["adapter_id"] == val["adapter_id"]
            and comp["model_family"] == val["model_family"]
            and comp["model_id"] == val["model_id"]
        )
        if same_tuple:
            return {
                "valid": False,
                "code": "SELF_VALIDATION_FORBIDDEN",
                "cross_family_verified": False,
                "coverage_grade": "self_validation_rejected",
                "distinct_adapters": len({v["adapter_id"] for v in normalized.values()}),
                "distinct_families": len({v["model_family"] for v in normalized.values()}),
                "roles": normalized,
            }
        if same_family:
            return {
                "valid": True,
                "code": "DEGRADED_SAME_FAMILY_SEPARATE_INSTANCE",
                "cross_family_verified": False,
                "coverage_grade": "degraded_same_family_distinct_session",
                "distinct_adapters": len({v["adapter_id"] for v in normalized.values()}),
                "distinct_families": len({v["model_family"] for v in normalized.values()}),
                "roles": normalized,
            }

    distinct_adapters = len({v["adapter_id"] for v in normalized.values()})
    distinct_families = len({v["model_family"] for v in normalized.values()})
    role_count = len(normalized)
    if distinct_families >= role_count and role_count >= 2:
        grade = "full_cross_family"
        cross_ok = True
        code = "OK"
    elif distinct_families >= 2:
        grade = "partial_cross_family"
        cross_ok = bool(comp and val and comp["model_family"] != val["model_family"])
        code = "OK_PARTIAL_FAMILY_REUSE"
    else:
        grade = "single_family_only"
        cross_ok = False
        code = "DEGRADED_SINGLE_FAMILY_ONLY"

    return {
        "valid": True,
        "code": code,
        "cross_family_verified": cross_ok,
        "coverage_grade": grade,
        "distinct_adapters": distinct_adapters,
        "distinct_families": distinct_families,
        "roles": normalized,
    }


def resolve_adapter_capabilities(
    inventory: Sequence[Mapping[str, Any]],
    *,
    roles: Sequence[str] = ("composer", "validator", "synthesizer"),
) -> Dict[str, Any]:
    """Select role assignments from an arbitrary host inventory of (adapter_id, model_family, model_id).

    Maximizes distinct model_family separation first and distinct adapter_id second,
    independently of how many CLI binaries exist on the host.
    """
    candidates: List[Dict[str, str]] = []
    for item in inventory:
        adapter_id = str(item.get("adapter_id", "")).strip().lower()
        model_family = str(item.get("model_family", "")).strip().lower()
        model_id = str(item.get("model_id", "")).strip()
        if adapter_id and model_family and model_id:
            candidates.append(
                {
                    "adapter_id": adapter_id,
                    "model_family": model_family,
                    "model_id": model_id,
                }
            )
    if not candidates:
        return {
            "ok": False,
            "code": "CAPABILITY_INVENTORY_EMPTY",
            "assignments": {},
            "routing": verify_cross_family_capability_routing({}),
        }

    assignments: Dict[str, Dict[str, str]] = {}
    used_families: set[str] = set()
    used_adapters: set[str] = set()
    used_models: set[tuple[str, str, str]] = set()

    for role in roles:
        chosen: Optional[Dict[str, str]] = None
        # Priority 1: unseen family AND unseen adapter
        for c in candidates:
            if c["model_family"] not in used_families and c["adapter_id"] not in used_adapters:
                chosen = c
                break
        # Priority 2: unseen family (multi-family adapter on same binary)
        if chosen is None:
            for c in candidates:
                if c["model_family"] not in used_families:
                    chosen = c
                    break
        # Priority 3: unseen (adapter, family, model) tuple
        if chosen is None:
            for c in candidates:
                key = (c["adapter_id"], c["model_family"], c["model_id"])
                if key not in used_models:
                    chosen = c
                    break
        # Priority 4: fallback to first available entry (degraded explicitly reported)
        if chosen is None:
            chosen = candidates[0]
        assignments[role] = dict(chosen)
        used_families.add(chosen["model_family"])
        used_adapters.add(chosen["adapter_id"])
        used_models.add((chosen["adapter_id"], chosen["model_family"], chosen["model_id"]))

    routing = verify_cross_family_capability_routing(assignments)
    return {
        "ok": bool(routing["valid"]),
        "code": routing["code"],
        "assignments": assignments,
        "routing": routing,
    }
