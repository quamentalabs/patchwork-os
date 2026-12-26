# SPDX-License-Identifier: Apache-2.0
"""Adversarial, contract, lifecycle, sanitizer, and clean-room tests for patchwork_os.artifact_engine."""
from __future__ import annotations

import base64
import json
from contextlib import ExitStack
from pathlib import Path

import pytest

from patchwork_os import artifact_studio
from patchwork_os.artifact_engine import (
    ArtifactComponentBase,
    ArtifactComponentRegistry,
    ArtifactEngine,
    ArtifactInitError,
    ArtifactRefusal,
    ArtifactSanitizer,
    CleanRoomLeakScanner,
    Node,
    SvgColorValidator,
    SyntheticShowcaseGenerator,
    load_studio_config,
)
from patchwork_os.class_flow import ComponentRegistry, FlowContext
from patchwork_os.config_loader import ConfigRefusal

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "artifact_studio.example.json"


def test_deterministic_seeded_showcase_and_jsonl_telemetry(tmp_path: Path) -> None:
    cfg = load_studio_config(CONFIG_PATH)
    log_path = tmp_path / "studio_flow.jsonl"
    out1 = tmp_path / "run1.html"
    md1 = tmp_path / "run1.md"
    out2 = tmp_path / "run2.html"
    md2 = tmp_path / "run2.md"

    with ArtifactEngine(cfg, jsonl_path=log_path) as eng:
        assert eng.synthetic is not None
        payload1 = eng.synthetic.generate(seed=202701)
        html1, markdown1, rec1 = eng.render_studio_document(payload1)
        eng.write_atomic(html1, out1, markdown1, md1)

    with ArtifactEngine(cfg) as eng2:
        assert eng2.synthetic is not None
        payload2 = eng2.synthetic.generate(seed=202701)
        html2, markdown2, rec2 = eng2.render_studio_document(payload2)
        eng2.write_atomic(html2, out2, markdown2, md2)

    assert html1 == html2
    assert markdown1 == markdown2
    assert rec1["html_sha256"] == rec2["html_sha256"]
    assert rec1["tabs_count"] == 8
    assert rec1["sanitizer"]["exact_diagrams"] >= 7
    assert "innerHTML" not in html1

    # Verify exact additive waterfall invariant: base + sum(deltas) == total
    wf = payload1["waterfall"]
    assert wf["base"] + sum(d["delta"] for d in wf["deltas"]) == wf["total"]

    # Verify LoggableBase pwos-class-flow-telemetry-v1 JSONL events emitted
    events = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    kinds = {e["event_kind"] for e in events}
    assert all(e["schema"] == "pwos-class-flow-telemetry-v1" for e in events)
    assert {"artifact.config.resolved", "artifact.sanitizer.passed", "artifact.privacy.scanned", "artifact.output.sealed"} <= kinds


def test_locked_keys_and_ancestor_override_refused() -> None:
    with pytest.raises(ConfigRefusal) as exc_req:
        load_studio_config(None)
    assert exc_req.value.code == "CONFIG_REQUIRED"

    with pytest.raises(ConfigRefusal) as exc_lock:
        load_studio_config(CONFIG_PATH, set_pairs=["allow_external_network=true"])
    assert exc_lock.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"

    with pytest.raises(ConfigRefusal) as exc_anc:
        load_studio_config(CONFIG_PATH, set_pairs=["cleanroom={}"])
    assert exc_anc.value.code == "LOCKED_KEY_OVERRIDE_REFUSED"

    with pytest.raises(ConfigRefusal) as exc_unk:
        load_studio_config(CONFIG_PATH, set_pairs=["unknown_top_key=1"])
    assert exc_unk.value.code == "UNKNOWN_SCHEMA_KEY"


def test_registry_duplicate_sealed_and_unknown_refusals() -> None:
    class _Dummy(ArtifactComponentBase):
        component_id = "dummy"
        def render(self, ctx: FlowContext, props, *, pointer: str = "") -> Node:
            return Node("div", {}, ("ok",))

    reg = ArtifactComponentRegistry()
    reg.register(_Dummy(name="d1", registry=reg.class_flow_registry))
    with pytest.raises(ArtifactRefusal) as exc_dup:
        reg.register(_Dummy(name="d2", registry=reg.class_flow_registry))
    assert exc_dup.value.code == "ART_REFUSE_DUP_COMPONENT"

    reg.seal()
    with pytest.raises(ArtifactRefusal) as exc_seal:
        class _Dummy2(ArtifactComponentBase):
            component_id = "dummy2"
        reg.register(_Dummy2(registry=reg.class_flow_registry))
    assert exc_seal.value.code == "ART_REFUSE_REGISTRY_SEALED"

    with pytest.raises(ArtifactRefusal) as exc_unk:
        reg.resolve("nonexistent")
    assert exc_unk.value.code == "ART_REFUSE_UNKNOWN_COMPONENT"
    assert reg.shutdown_all() is True


@pytest.mark.parametrize(
    "bad_html,expected_code",
    [
        ("<iframe src='x'></iframe>", "ART_REFUSE_FORBIDDEN_TAG"),
        ("<form><input type='text'></form>", "ART_REFUSE_FORBIDDEN_TAG"),
        ("<button onclick='alert(1)'>x</button>", "ART_REFUSE_INLINE_HANDLER"),
        ("<a href='javascript:alert(1)'>x</a>", "ART_REFUSE_UNSAFE_URI"),
        ("<a href='https://cdn.example.com/x.js'>x</a>", "ART_REFUSE_NETWORK_REF"),
        ("<input type='password' name='p'>", "ART_REFUSE_UNSAFE_INPUT_TYPE"),
        ("<input type='file' name='f'>", "ART_REFUSE_UNSAFE_INPUT_TYPE"),
        ("<div id='dup'>a</div><div id='dup'>b</div>", "ART_REFUSE_DUP_ID"),
        ("<svg viewBox='0 0 10 10'><line stroke='#262626' x1='0' y1='0' x2='10' y2='10'></line></svg>", "ART_REFUSE_LOW_CONTRAST_STROKE"),
        ("<svg viewBox='0 0 10 10'><line stroke='rgba(255,255,255,0.4)' x1='0' y1='0' x2='10' y2='10'></line></svg>", "ART_REFUSE_LOW_CONTRAST_STROKE"),
        ("<svg viewBox='0 0 10 10'><line stroke='hsl(0, 0%, 15%)' x1='0' y1='0' x2='10' y2='10'></line></svg>", "ART_REFUSE_LOW_CONTRAST_STROKE"),
        ("<svg viewBox='0 0 10 10'><line stroke='var(--line)' x1='0' y1='0' x2='10' y2='10'></line></svg>", "ART_REFUSE_LOW_CONTRAST_STROKE"),
    ],
)
def test_sanitizer_negative_controls(bad_html: str, expected_code: str) -> None:
    with ArtifactSanitizer("TestSan") as san:
        with pytest.raises(ArtifactRefusal) as exc:
            san.audit_html(bad_html)
        assert exc.value.code == expected_code


def test_cleanroom_scanner_refuses_without_echoing_canary(tmp_path: Path) -> None:
    canary = "ULTRA-SECRET-CANARY-98765"
    b64_canary = base64.b64encode(canary.encode("utf-8")).decode("ascii")
    log_path = tmp_path / "scan.jsonl"
    with CleanRoomLeakScanner("TestScan", config={"forbidden_terms": [canary], "forbidden_posix_roots": ["home"]}, jsonl_path=log_path) as scn:
        for payload in (
            f"prefix {canary} suffix",
            f"encoded {b64_canary} value",
            "contact alice@example.com",
            "host 192.168.10.20",
        ):
            with pytest.raises(ArtifactRefusal) as exc:
                scn.scan_text(payload, pointer="unit")
            assert exc.value.code == "ARTIFACT_CLEANROOM_LEAK"
            assert canary not in str(exc.value)
            assert "alice@example.com" not in str(exc.value)
    if log_path.is_file():
        assert canary not in log_path.read_text(encoding="utf-8")


def test_partial_init_exitstack_unwinds_and_writes_zero_bytes(tmp_path: Path) -> None:
    events: list[str] = []

    class _CompA(ArtifactComponentBase):
        component_id = "comp_a"
        def initialize(self) -> None:
            events.append("init_a")
            self.add_cleanup(lambda: events.append("cleanup_a"))
        def shutdown(self) -> None:
            events.append("shutdown_a")

    class _CompB(ArtifactComponentBase):
        component_id = "comp_b"
        def initialize(self):
            events.append("init_b_fail")
            return False

    out_target = tmp_path / "never_written.html"
    reg = ArtifactComponentRegistry()
    with pytest.raises(ArtifactInitError):
        with ExitStack() as stack:
            reg.register(_CompA(registry=reg.class_flow_registry))
            stack.callback(reg.shutdown_all)
            reg.register(_CompB(registry=reg.class_flow_registry))
            out_target.write_text("should not happen", encoding="utf-8")

    assert events == ["init_a", "init_b_fail", "shutdown_a", "cleanup_a"]
    assert not out_target.exists()


def test_cli_showcase_and_lint_roundtrip(tmp_path: Path, capsys) -> None:
    out_html = tmp_path / "studio.html"
    rc = artifact_studio.main(["--config-json", str(CONFIG_PATH), "showcase", "--out", str(out_html)])
    assert rc == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["ok"] is True and out_html.is_file() and out_html.with_suffix(".md").is_file()

    rc_lint = artifact_studio.main(["--config-json", str(CONFIG_PATH), "lint", "--file", str(out_html)])
    assert rc_lint == 0
    lint_rec = json.loads(capsys.readouterr().out)
    assert lint_rec["ok"] is True and lint_rec["sanitizer"]["exact_diagrams"] >= 7
