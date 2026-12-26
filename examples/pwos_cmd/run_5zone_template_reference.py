# SPDX-License-Identifier: Apache-2.0
"""Runnable LoggableBase verifier for the canonical 5-zone pwos-cmd reference template."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from patchwork_os.artifact_engine import CleanRoomLeakScanner
from patchwork_os.class_flow import FlowComponentBase
from patchwork_os.template_generator import load_config, render_html, validate_layout


class CanonicalFiveZoneReferenceVerifier(FlowComponentBase):
    """Verify byte-identical regeneration and clean-room zero-leak status for pwos-cmd 5-zone reference."""

    def verify(self, config_path: Path, reference_html: Path) -> dict:
        with self.span("pwos_cmd.verify_reference"):
            cfg = load_config(config_path)
            layout = validate_layout(cfg, cfg)
            rendered = render_html(cfg, cfg)
            if not reference_html.is_file():
                raise FileNotFoundError(f"Canonical reference missing: {reference_html}")
            existing = reference_html.read_text(encoding="utf-8")
            byte_identical = existing.replace("\r\n", "\n") == rendered.replace("\r\n", "\n")
            with CleanRoomLeakScanner("CmdRefCleanRoom", config={"forbidden_posix_roots": ["home", "Users", "mnt", "srv"]}) as scanner:
                cleanroom = scanner.scan_text(existing, pointer=reference_html.name)
            digest = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
            self.log_event("pwos_cmd.reference.verified", byte_identical=byte_identical, groups=layout["group_count"])
            return {
                "ok": bool(byte_identical and cleanroom["ok"]),
                "byte_identical": byte_identical,
                "group_count": layout["group_count"],
                "zones_used": layout["zones_used"],
                "sha256": digest,
                "cleanroom": cleanroom,
            }


def main() -> int:
    cfg_path = REPO_ROOT / "config" / "template_generator.example.json"
    ref_path = REPO_ROOT / "examples" / "pwos_cmd" / "canonical_5zone_cockpit_reference.html"
    with CanonicalFiveZoneReferenceVerifier("CmdRefVerifier") as verifier:
        receipt = verifier.verify(cfg_path, ref_path)
    print(json.dumps(receipt, indent=2, ensure_ascii=False))
    return 0 if receipt["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
