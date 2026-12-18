# SPDX-License-Identifier: Apache-2.0
"""Hash-chained append-only ledger: chain, tamper, torn tail, idempotency, reserved keys."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from patchwork_os.config_loader import ConfigRefusal, resolve_locked_config
from patchwork_os.hash_chain_ledger import (
    GENESIS,
    HashChainLedger,
    LedgerError,
    canonical_bytes,
    row_digest,
    selftest,
    verify_rows,
)


def test_append_chain_and_digest_definition(tmp_path: Path) -> None:
    ledger = HashChainLedger(tmp_path / "bus.jsonl")
    first = ledger.append({"kind": "request", "body": "hello"})
    second = ledger.append(lambda rows: {"kind": "reply", "seq": len(rows) + 1})
    assert first["prev_sha256"] == GENESIS
    assert second["prev_sha256"] == first["sha256"] and second["seq"] == 2
    body = {k: v for k, v in second.items() if k != "sha256"}
    assert second["sha256"] == row_digest(body)
    lines = (tmp_path / "bus.jsonl").read_bytes().splitlines()
    assert lines[1] == canonical_bytes(second)
    assert ledger.verify() == {"ok": True, "rows": 2, "error": None, "torn_tail": False}
    assert verify_rows(ledger.rows())["ok"] is True


def test_reserved_keys_and_tamper_fail_closed(tmp_path: Path) -> None:
    ledger = HashChainLedger(tmp_path / "d.jsonl")
    with pytest.raises(LedgerError) as exc:
        ledger.append({"sha256": "x"})
    assert exc.value.code == "LEDGER_RESERVED_KEY"
    for idx in range(3):
        ledger.append({"n": idx})
    path = tmp_path / "d.jsonl"
    path.write_bytes(path.read_bytes().replace(b'"n":1', b'"n":7', 1))
    assert ledger.verify()["ok"] is False
    with pytest.raises(LedgerError) as exc_append:
        ledger.append({"n": 99})
    assert exc_append.value.code.startswith("LEDGER_INVALID_AT_")


def test_torn_tail_is_quarantined_and_repaired(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    ledger = HashChainLedger(path)
    ledger.append({"n": 1})
    with path.open("ab") as fh:
        fh.write(b'{"n":2,"utc":"2026')
    assert ledger.verify()["torn_tail"] is True
    row = ledger.append({"n": 3})
    rows = ledger.rows()
    assert [r.get("kind") for r in rows] == [None, "ledger_repair", None]
    assert rows[1]["dropped_bytes"] == len(b'{"n":2,"utc":"2026')
    assert (tmp_path / rows[1]["quarantine"]).is_file()
    assert row["prev_sha256"] == rows[1]["sha256"]
    assert ledger.verify()["ok"] is True


def test_idempotent_existing_probe(tmp_path: Path) -> None:
    ledger = HashChainLedger(tmp_path / "k.jsonl")
    probe = lambda rows: next((r for r in rows if r.get("key") == "k1"), None)  # noqa: E731
    a = ledger.append({"key": "k1", "body": "x"}, existing=probe)
    b = ledger.append({"key": "k1", "body": "x"}, existing=probe)
    assert a == b and ledger.verify()["rows"] == 1


def test_selftest_observation(tmp_path: Path) -> None:
    assert selftest(tmp_path) == {"clean_ok": True, "clean_rows": 3, "tamper_detected": True}


def test_resolve_locked_config_precedence_and_refusals(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"schema_version": 1, "kind": "k", "security_locked_keys": ["authority"],
                               "authority": "plan_only", "limits": {"a": 1, "b": 2}}), encoding="utf-8")
    merged = resolve_locked_config(cfg, {"limits": {"a": 5}}, ["limits.b=7"], expected_kind="k")
    assert merged["limits"] == {"a": 5, "b": 7}
    assert merged["_config_provenance"]["effective_sha256"].startswith("sha256:")
    for bad_input, bad_set, code in (
        ({"authority": "live"}, None, "LOCKED_KEY_OVERRIDE_REFUSED"),
        (None, ["authority=live"], "LOCKED_KEY_OVERRIDE_REFUSED"),
        (None, ["security_locked_keys=[]"], "LOCKED_KEY_OVERRIDE_REFUSED"),
        (None, ["unknown_key=1"], "UNKNOWN_SCHEMA_KEY"),
    ):
        with pytest.raises(ConfigRefusal) as exc:
            resolve_locked_config(cfg, bad_input, bad_set)
        assert exc.value.code == code
    with pytest.raises(ConfigRefusal) as exc_kind:
        resolve_locked_config(cfg, expected_kind="other")
    assert exc_kind.value.code == "CONFIG_KIND_MISMATCH"
    dup = tmp_path / "dup.json"
    dup.write_text('{"schema_version": 1, "kind": "k", "kind": "k2"}', encoding="utf-8")
    with pytest.raises(ConfigRefusal) as exc_dup:
        resolve_locked_config(dup)
    assert exc_dup.value.code == "DUPLICATE_JSON_KEY"
