# SPDX-License-Identifier: Apache-2.0
"""Self-evolution loop: RuntimeAcceptance + LearningAcceptance + FRR evidence verifier.

The loop closes one bounded learning round without ever letting a caller grade its own
work:

1. ``validate``  a caller evidence packet is checked whole (task, tags, claims with
   sources, verification RED/GREEN/REFACTOR/EXERCISE, both acceptance gates, optional
   FRR and 3xPR).  A submitted ``runtime_acceptance.status == "verified"`` is refused
   (``RUNTIME_SELF_ASSERT_REFUSED``): only an executed runner can produce it.  Every
   ``not_run`` must name the missing input.
2. ``run``       executes a runner declared in the *config layer only* (``runners`` is a
   security-locked key, so input-json and ``--set`` can never add a command), writes the
   packet, re-opens it byte-identical, appends a hash-chained ledger event and only then
   issues an ``executed_observation`` receipt bound to the packet digest.
3. ``report``    joins ledger events and receipts: ``unattested``, ``binding_mismatch``,
   ``receipt_failed`` or ``attested``; RuntimeAcceptance is ``verified`` only for an
   attested PASS receipt on the named surface.  LearningAcceptance is computed
   separately and never upgrades RuntimeAcceptance.
4. ``retrieve``  feed-forward: past events ranked by tag overlap, then standing (failures
   demoted, never dropped), then recency.  Retrieved events guide work; they are never
   authority.
5. ``qualify``   the round's eligibility verdict.  An ineligible verdict is the result,
   not a problem to route around.

Mode derivation (``green``/``yellow``/``red``) can only escalate a requested mode.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config
from .hash_chain_ledger import HashChainLedger, LedgerError, canonical_bytes

CONFIG_KIND = "pwos-self-evolution-loop-config"
ACCEPTANCE_STATES = ("verified", "blocked", "not_run")
RESULTS = ("success", "failure", "partial")
CONFIDENCE = ("high", "medium", "low")
FRR_KEYS = ("Forward", "Reverse", "Roundtrip")
THREE_X_PR_KEYS = ("Plan", "Purpose", "Procedure", "Reason", "Reference", "Result")
VERIFICATION_KEYS = ("red", "green", "refactor", "exercise")
MODE_RANK = {"green": 0, "yellow": 1, "red": 2}
RECEIPT_FIELDS = frozenset({
    "schema_version", "kind", "issuer", "surface", "observed_at", "result_code", "observation_summary",
    "observation_sha256", "exit_code", "artifact_sha256", "runner_sha256", "event_id", "task_id",
})
SHA_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class EvidenceRefusal(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def sha256_prefixed(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _single_line(value: Any, limit: int, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\n" in value or len(value) > limit:
        raise EvidenceRefusal("FIELD_INVALID", field)
    return value


def _string_list(value: Any, field: str, *, min_items: int = 1, max_items: int = 64, max_len: int = 2048) -> List[str]:
    if not isinstance(value, list) or not (min_items <= len(value) <= max_items):
        raise EvidenceRefusal("FIELD_INVALID", field)
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > max_len:
            raise EvidenceRefusal("FIELD_INVALID", field)
    return value


def _substantive(text: str, min_word_chars: int) -> bool:
    return len(re.findall(r"\w", text)) >= min_word_chars


# ---------------------------------------------------------------------------
# Evidence validation
# ---------------------------------------------------------------------------

def validate_evidence(doc: Mapping[str, Any], limits: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate a caller packet whole; returns a normalized copy with derived FRR."""
    if not isinstance(doc, Mapping):
        raise EvidenceRefusal("EVIDENCE_NOT_OBJECT")
    try:
        canonical_bytes(doc)
    except ValueError as exc:
        raise EvidenceRefusal("EVIDENCE_NONFINITE", str(exc)) from exc
    task_id = _single_line(doc.get("task_id"), int(limits["task_id_max"]), "task_id")
    tags = _string_list(doc.get("tags"), "tags", max_items=int(limits["tags_max"]), max_len=128)
    claims = doc.get("claims")
    if not isinstance(claims, list) or len(claims) > int(limits["claims_max"]):
        raise EvidenceRefusal("FIELD_INVALID", "claims")
    for idx, claim in enumerate(claims):
        if not isinstance(claim, Mapping) or not str(claim.get("claim", "")).strip():
            raise EvidenceRefusal("FIELD_INVALID", f"claims[{idx}]")
        sources = claim.get("sources")
        if not isinstance(sources, list) or not sources:
            raise EvidenceRefusal("CLAIM_SOURCE_REQUIRED", f"claims[{idx}]")
        for src in sources:
            if not isinstance(src, Mapping) or not str(src.get("uri", "")).strip() \
                    or not str(src.get("captured_at", "")).strip() or src.get("confidence") not in CONFIDENCE:
                raise EvidenceRefusal("FIELD_INVALID", f"claims[{idx}].sources")
    min_reason = int(limits["not_run_reason_min_chars"])
    gates: Dict[str, Dict[str, Any]] = {}
    for gate in ("runtime_acceptance", "learning_acceptance"):
        value = doc.get(gate)
        if not isinstance(value, Mapping) or value.get("status") not in ACCEPTANCE_STATES:
            raise EvidenceRefusal("FIELD_INVALID", gate)
        evidence = _string_list(value.get("evidence"), f"{gate}.evidence")
        if value["status"] == "not_run" and not any(_substantive(e, min_reason) for e in evidence):
            raise EvidenceRefusal("NOT_RUN_REASON_REQUIRED", gate)
        gates[gate] = {"status": value["status"], "evidence": list(evidence)}
    if gates["runtime_acceptance"]["status"] == "verified":
        raise EvidenceRefusal("RUNTIME_SELF_ASSERT_REFUSED", "only an executed runner receipt can verify runtime")
    if doc.get("result") not in RESULTS:
        raise EvidenceRefusal("FIELD_INVALID", "result")
    verification = doc.get("verification")
    if not isinstance(verification, Mapping) or set(verification) != set(VERIFICATION_KEYS):
        raise EvidenceRefusal("FIELD_INVALID", "verification")
    for key in VERIFICATION_KEYS:
        _string_list(verification[key], f"verification.{key}")
    for key in ("lessons", "assimilation", "counter_limits", "adversarial_attacks"):
        if key in doc:
            _string_list(doc[key], key, min_items=0)
    frr = doc.get("frr")
    if frr is not None:
        if not isinstance(frr, Mapping) or set(frr) != set(FRR_KEYS):
            raise EvidenceRefusal("FRR_KEYS_INVALID", "must contain exactly: " + ", ".join(FRR_KEYS))
        for key in FRR_KEYS:
            _string_list(frr[key], f"frr.{key}")
    else:
        frr = derive_frr(doc)
    pr = doc.get("three_x_pr")
    if pr is not None and (not isinstance(pr, Mapping) or set(pr) != set(THREE_X_PR_KEYS)
                           or any(not str(pr[k]).strip() for k in THREE_X_PR_KEYS)):
        raise EvidenceRefusal("THREE_X_PR_INVALID", "must contain exactly: " + ", ".join(THREE_X_PR_KEYS))
    out = dict(doc)
    out.update({"task_id": task_id, "tags": list(tags), "frr": frr,
                "runtime_acceptance": gates["runtime_acceptance"], "learning_acceptance": gates["learning_acceptance"]})
    return out


def derive_frr(doc: Mapping[str, Any]) -> Dict[str, List[str]]:
    verification = doc.get("verification", {})
    forward = [f"RED: {r}" for r in verification.get("red", [])] + [f"GREEN: {g}" for g in verification.get("green", [])]
    reverse = [f"Claim traces to {s['uri']}: {c['claim']}" for c in doc.get("claims", []) for s in c.get("sources", [])[:1]]
    return {"Forward": forward or ["not_run: no RED/GREEN observation supplied"],
            "Reverse": reverse or ["not_run: no sourced claim supplied"],
            "Roundtrip": list(verification.get("exercise", [])) or ["not_run: no consumer exercise supplied"]}


def derive_mode(doc: Mapping[str, Any], requested: Optional[str] = None) -> str:
    gates = [doc["runtime_acceptance"]["status"], doc["learning_acceptance"]["status"]]
    if "blocked" in gates or doc.get("result") == "failure":
        derived = "red"
    elif "not_run" in gates or doc.get("result") == "partial" or any(
            s.get("confidence") == "low" for c in doc.get("claims", []) for s in c.get("sources", [])):
        derived = "yellow"
    else:
        derived = "green"
    if requested is None:
        return derived
    if requested not in MODE_RANK:
        raise EvidenceRefusal("MODE_INVALID", str(requested))
    return max(requested, derived, key=lambda m: MODE_RANK[m])


# ---------------------------------------------------------------------------
# Receipts and attestation
# ---------------------------------------------------------------------------

def validate_receipt(receipt: Mapping[str, Any], *, issuer: str, task_id: str) -> None:
    keys = set(receipt)
    if keys != RECEIPT_FIELDS:
        raise EvidenceRefusal("RECEIPT_FIELDS_INVALID", ",".join(sorted(keys ^ RECEIPT_FIELDS)))
    if type(receipt["schema_version"]) is not int or receipt["schema_version"] != 1:
        raise EvidenceRefusal("RECEIPT_FIELDS_INVALID", "schema_version")
    if receipt["kind"] != "executed_observation" or receipt["issuer"] != issuer:
        raise EvidenceRefusal("RECEIPT_ISSUER_INVALID")
    if receipt["result_code"] not in ("PASS", "FAIL"):
        raise EvidenceRefusal("RECEIPT_FIELDS_INVALID", "result_code")
    summary = receipt["observation_summary"]
    if not isinstance(summary, str) or "\n" in summary or len(summary) > 512:
        raise EvidenceRefusal("RECEIPT_FIELDS_INVALID", "observation_summary")
    if receipt["observation_sha256"] != sha256_prefixed(summary.encode("utf-8")):
        raise EvidenceRefusal("RECEIPT_OBSERVATION_MISMATCH")
    if type(receipt["exit_code"]) is not int or not (-32768 <= receipt["exit_code"] <= 32767):
        raise EvidenceRefusal("RECEIPT_FIELDS_INVALID", "exit_code")
    for key in ("artifact_sha256", "runner_sha256"):
        if not SHA_RE.match(str(receipt[key])):
            raise EvidenceRefusal("RECEIPT_FIELDS_INVALID", key)
    try:
        datetime.fromisoformat(str(receipt["observed_at"]).replace("Z", "+00:00")).utcoffset()
    except ValueError as exc:
        raise EvidenceRefusal("RECEIPT_FIELDS_INVALID", "observed_at") from exc
    if receipt["task_id"] != task_id:
        raise EvidenceRefusal("RECEIPT_TASK_MISMATCH")


def attestation_verdict(event: Mapping[str, Any], receipts: Sequence[Mapping[str, Any]]) -> str:
    candidates = [r for r in receipts if r.get("kind") == "executed_observation" and r.get("event_id") == event.get("event_id")]
    if not candidates:
        return "unattested"
    verdicts = []
    for r in candidates:
        if r.get("artifact_sha256") != "sha256:" + str(event.get("packet_sha256")):
            verdicts.append("binding_mismatch")
        elif r.get("result_code") != "PASS":
            verdicts.append("receipt_failed")
        else:
            verdicts.append("attested")
    return "attested" if "attested" in verdicts else verdicts[0]


def runtime_acceptance(event: Mapping[str, Any], receipts: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    verdict = attestation_verdict(event, receipts)
    if verdict == "attested":
        return {"status": "verified", "attestation": verdict, "surface": event.get("surface")}
    if verdict in ("receipt_failed", "binding_mismatch"):
        return {"status": "blocked", "attestation": verdict, "surface": event.get("surface")}
    return {"status": "not_run", "attestation": verdict, "surface": event.get("surface"),
            "reason": "no executed runner receipt is bound to this event"}


def learning_acceptance(packet: Mapping[str, Any]) -> Dict[str, Any]:
    """Caller-supplied semantic closure, accepted only when each claim is sourced and lessons exist."""
    status = packet["learning_acceptance"]["status"]
    if status != "verified":
        return {"status": status, "evidence": packet["learning_acceptance"]["evidence"]}
    lessons = [l for l in packet.get("lessons", []) if l.strip()]
    if not lessons:
        return {"status": "not_run", "reason": "LEARNING_UNSUPPORTED: no lesson recorded"}
    if any(all(s.get("confidence") == "low" for s in c.get("sources", [])) for c in packet.get("claims", [])):
        return {"status": "not_run", "reason": "LEARNING_UNSUPPORTED: a claim rests only on low-confidence sources"}
    return {"status": "verified", "evidence": packet["learning_acceptance"]["evidence"], "lessons": lessons}


# ---------------------------------------------------------------------------
# Ledger-backed loop
# ---------------------------------------------------------------------------

class EvolutionLoop:
    def __init__(self, cfg: Mapping[str, Any]) -> None:
        self.cfg = cfg
        state = Path(cfg["state_dir"])
        self.state_dir = state
        self.ledger = HashChainLedger(state / "learning-events.jsonl")
        self.receipts = HashChainLedger(state / "receipts.jsonl")
        self.issuer = str(cfg["issuer_id"])

    def _runner_argv(self, surface: str) -> List[str]:
        runners = self.cfg.get("runners", {})
        if surface not in runners:
            raise EvidenceRefusal("RUNNER_UNDECLARED", surface)
        argv = [sys.executable if part == "{python}" else str(part) for part in runners[surface]["argv"]]
        if not argv:
            raise EvidenceRefusal("RUNNER_UNDECLARED", surface)
        return argv

    def run(self, packet_doc: Mapping[str, Any], surface: str) -> Dict[str, Any]:
        packet = validate_evidence(packet_doc, self.cfg["limits"])
        argv = self._runner_argv(surface)
        spec = self.cfg["runners"][surface]
        cwd = Path(spec.get("cwd", "."))
        try:
            proc = subprocess.run(argv, cwd=cwd, capture_output=True, shell=False, timeout=float(spec.get("timeout_s", 120)),
                                  creationflags=NO_WINDOW)
            exit_code = proc.returncode
            tail = (proc.stdout or b"").decode("utf-8", errors="replace").strip().splitlines()[-1:] or [""]
        except (OSError, subprocess.TimeoutExpired) as exc:
            exit_code, tail = -1, [type(exc).__name__]
        summary = f"surface={surface} exit={exit_code} tail={tail[0][:200]}".replace("\n", " ")[:512]
        packets = self.state_dir / "packets"
        packets.mkdir(parents=True, exist_ok=True)
        raw = canonical_bytes({**packet, "surface": surface, "runner_argv_sha256": sha256_prefixed(canonical_bytes(argv))})
        packet_sha = hashlib.sha256(raw).hexdigest()
        packet_path = packets / f"{packet_sha[:16]}.json"
        packet_path.write_bytes(raw)
        if packet_path.read_bytes() != raw:
            raise EvidenceRefusal("PACKET_REOPEN_MISMATCH", packet_path.name)
        submitted = len(packet_doc.get("runtime_acceptance", {}).get("receipts", []) or [])
        # LearningAcceptance is computed ONCE from the persisted packet and that exact verdict is what the
        # ledger, the return value, report and qualify see; the caller's claimed status is only an input.
        learning = learning_acceptance(packet)
        event = self.ledger.append(lambda rows: {
            "kind": "learning_event", "event_id": f"evt-{len(rows) + 1:06d}-{packet_sha[:8]}",
            "task_id": packet["task_id"], "tags": packet["tags"], "result": packet["result"], "surface": surface,
            "packet_sha256": packet_sha, "packet_path": packet_path.name, "submitted_receipt_claim_count": submitted,
            "learning_status": learning["status"], "learning_reason": learning.get("reason"),
            "lessons": packet.get("lessons", []), "outcome": None,
        })
        receipt = {
            "schema_version": 1, "kind": "executed_observation", "issuer": self.issuer, "surface": surface,
            "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "result_code": "PASS" if exit_code == 0 else "FAIL", "observation_summary": summary,
            "observation_sha256": sha256_prefixed(summary.encode("utf-8")), "exit_code": int(exit_code),
            "artifact_sha256": "sha256:" + packet_sha, "runner_sha256": sha256_prefixed(canonical_bytes(argv)),
            "event_id": event["event_id"], "task_id": packet["task_id"],
        }
        validate_receipt(receipt, issuer=self.issuer, task_id=packet["task_id"])
        self.receipts.append(receipt)
        runtime = runtime_acceptance(event, [receipt])
        return {"event": event, "receipt": receipt,
                "runtime_acceptance": runtime,
                "learning_acceptance": learning,
                "mode": derive_mode({**packet, "runtime_acceptance": {"status": runtime["status"]},
                                     "learning_acceptance": {"status": learning["status"]}})}

    def _receipt_rows(self) -> List[Dict[str, Any]]:
        return [{k: v for k, v in r.items() if k not in ("utc", "prev_sha256", "sha256")} for r in self.receipts.rows()]

    def _stored_packet(self, event: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """Re-open the packet an event is bound to; ``None`` when it is missing or its digest differs."""
        name = str(event.get("packet_path", ""))
        if not re.fullmatch(r"[0-9a-f]{16}\.json", name):
            return None
        path = self.state_dir / "packets" / name
        if not path.is_file():
            return None
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != event.get("packet_sha256"):
            return None
        try:
            doc = json.loads(raw.decode("utf-8"))
        except ValueError:
            return None
        return doc if isinstance(doc, dict) else None

    def event_learning(self, event: Mapping[str, Any]) -> Dict[str, Any]:
        """LearningAcceptance re-derived from the stored packet (legacy rows included).

        The recomputed verdict is authoritative; a row only stays ``verified`` when the stored packet
        still verifies AND the recorded status agrees, so an older row written from the caller's claim
        (e.g. ``verified`` with ``lessons: []``) is reported as ``not_run``.
        """
        recorded = event.get("learning_status")
        packet = self._stored_packet(event)
        if packet is None:
            return {"status": "not_run", "recorded": recorded,
                    "reason": "LEARNING_PACKET_UNAVAILABLE: stored packet missing or digest mismatch"}
        try:
            computed = learning_acceptance(packet)
        except (KeyError, TypeError, AttributeError):
            return {"status": "not_run", "recorded": recorded, "reason": "LEARNING_PACKET_INVALID"}
        status = computed["status"]
        if status == "verified" and recorded != "verified":
            status = recorded if recorded in ACCEPTANCE_STATES else "not_run"
        out = {"status": status, "recorded": recorded, "recorded_matches": recorded == computed["status"]}
        if computed.get("reason"):
            out["reason"] = computed["reason"]
        return out

    def report(self) -> Dict[str, Any]:
        events = [r for r in self.ledger.rows() if r.get("kind") == "learning_event"]
        receipts = self._receipt_rows()
        known = {e["event_id"] for e in events}
        rows = []
        for e in events:
            learning = self.event_learning(e)
            row = {"event_id": e["event_id"], "task_id": e["task_id"], "surface": e["surface"],
                   "attestation": attestation_verdict(e, receipts),
                   "runtime_acceptance": runtime_acceptance(e, receipts)["status"],
                   "learning_status": learning["status"], "learning_recorded_status": learning["recorded"]}
            if learning.get("reason"):
                row["learning_reason"] = learning["reason"]
            rows.append(row)
        return {"ledger": self.ledger.verify(), "receipts_ledger": self.receipts.verify(), "events": rows,
                "orphan_receipts": sorted(r["event_id"] for r in receipts if r.get("event_id") not in known)}

    def record_outcome(self, event_id: str, outcome: str, unforeseen: Sequence[str]) -> Dict[str, Any]:
        events = {r["event_id"] for r in self.ledger.rows() if r.get("kind") == "learning_event"}
        if event_id not in events:
            raise EvidenceRefusal("EVENT_UNKNOWN", event_id)
        if not outcome.strip():
            raise EvidenceRefusal("OUTCOME_REQUIRED")
        return self.ledger.append({"kind": "outcome", "event_id": event_id, "outcome": outcome,
                                   "unforeseen_impacts": list(unforeseen)})

    def retrieve(self, tags: Sequence[str], limit: int) -> List[Dict[str, Any]]:
        wanted = {t.casefold() for t in tags}
        events = [r for r in self.ledger.rows() if r.get("kind") == "learning_event"]
        ranked = []
        for idx, e in enumerate(events):
            overlap = len(wanted & {t.casefold() for t in e.get("tags", [])})
            if not overlap:
                continue
            standing = 0 if e.get("result") != "failure" and self.event_learning(e)["status"] != "blocked" else 1
            ranked.append((-overlap, standing, -idx, e))
        ranked.sort(key=lambda t: t[:3])
        return [{"event_id": e["event_id"], "task_id": e["task_id"], "tags": e["tags"], "result": e["result"],
                 "lessons": e.get("lessons", []), "authority": "guidance_only"} for *_, e in ranked[:limit]]

    def qualify(self) -> Dict[str, Any]:
        thresholds = self.cfg["qualification"]
        report = self.report()
        outcomes = {r["event_id"] for r in self.ledger.rows() if r.get("kind") == "outcome"}
        reasons = []
        if not report["ledger"]["ok"] or not report["receipts_ledger"]["ok"]:
            reasons.append("LEDGER_INVALID")
        attested = [e for e in report["events"] if e["attestation"] == "attested"]
        if len(attested) < int(thresholds["min_attested_events"]):
            reasons.append(f"ATTESTED_EVENTS_BELOW_MIN:{len(attested)}<{thresholds['min_attested_events']}")
        if any(e["attestation"] in ("receipt_failed", "binding_mismatch") for e in report["events"]):
            reasons.append("OPEN_FAILED_RECEIPT")
        closed = [e for e in attested if e["event_id"] in outcomes]
        if len(closed) < int(thresholds["min_closed_outcomes"]):
            reasons.append(f"CLOSED_OUTCOMES_BELOW_MIN:{len(closed)}<{thresholds['min_closed_outcomes']}")
        if thresholds.get("require_learning_verified") and not any(e["learning_status"] == "verified" for e in attested):
            reasons.append("LEARNING_NOT_VERIFIED")
        return {"verdict": "eligible" if not reasons else "ineligible", "reasons": reasons,
                "authority": self.cfg["authority"], "attested_events": len(attested), "closed_outcomes": len(closed)}


def load_config(config_json: Any, input_json: Any = None, set_pairs: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    cfg = resolve_locked_config(config_json, input_json, set_pairs, expected_kind=CONFIG_KIND,
                                allow_new_top_keys=("packet", "surface", "tags", "event_id", "outcome", "unforeseen", "mode"))
    for key in ("runners", "issuer_id", "authority"):
        if key not in cfg["security_locked_keys"]:
            raise ConfigRefusal("CONFIG_INVALID", f"{key} must be security-locked")
    if cfg["authority"] != "propose_only":
        raise ConfigRefusal("CONFIG_INVALID", "authority must be propose_only")
    return cfg


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pwos self-evolution", description=__doc__.splitlines()[0])
    add_three_layer_cli_arguments(parser)
    parser.add_argument("command", choices=("validate", "run", "report", "retrieve", "record-outcome", "qualify"))
    args = parser.parse_args(argv)
    try:
        if not args.config_json:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json")
        cfg = load_config(args.config_json, args.input_json, args.manual_set)
        loop = EvolutionLoop(cfg)
        if args.command == "validate":
            packet = validate_evidence(cfg.get("packet", {}), cfg["limits"])
            result: Dict[str, Any] = {"ok": True, "mode": derive_mode(packet, cfg.get("mode")), "frr": packet["frr"],
                                      "learning_acceptance": learning_acceptance(packet),
                                      "runtime_acceptance": {"status": packet["runtime_acceptance"]["status"],
                                                             "note": "runtime verification requires the run subcommand"}}
        elif args.command == "run":
            result = loop.run(cfg.get("packet", {}), str(cfg.get("surface", "")))
        elif args.command == "report":
            result = loop.report()
        elif args.command == "retrieve":
            result = {"events": loop.retrieve(cfg.get("tags", []), int(cfg["retrieval_limit"]))}
        elif args.command == "record-outcome":
            result = loop.record_outcome(str(cfg.get("event_id", "")), str(cfg.get("outcome", "")), cfg.get("unforeseen", []))
        else:
            result = loop.qualify()
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (ConfigRefusal, EvidenceRefusal, LedgerError) as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
