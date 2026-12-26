# SPDX-License-Identifier: Apache-2.0
"""Canonical CLI entry point (`pwos artifact-studio`) for the LoggableBase modular artifact engine."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .artifact_engine import (
    ArtifactEngine,
    ArtifactRefusal,
    ArtifactSanitizer,
    CleanRoomLeakScanner,
    load_studio_config,
)
from .artifact_engine.engine import EXPECTED_KIND
from .config_loader import ConfigRefusal, add_three_layer_cli_arguments, resolve_locked_config


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="pwos artifact-studio",
        description="LoggableBase plug-and-play interactive 8-tab HTML/SVG studio renderer and linter.",
    )
    add_three_layer_cli_arguments(ap)
    ap.add_argument("--jsonl-log", type=Path, default=None, help="Optional pwos-class-flow-telemetry-v1 JSONL output path")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("contract", help="Print sealed schema, locked keys, and registered component inventory")
    p_show = sub.add_parser("showcase", help="Render the clean-room 8-tab synthetic showcase HTML + 1:1 Markdown")
    p_show.add_argument("--out", type=Path, required=True)
    p_show.add_argument("--md-out", type=Path, default=None)
    p_show.add_argument("--seed", type=int, default=None)
    p_build = sub.add_parser("build", help="Render a custom studio input JSON file to HTML + 1:1 Markdown")
    p_build.add_argument("--studio-input", type=Path, required=True)
    p_build.add_argument("--out", type=Path, required=True)
    p_build.add_argument("--md-out", type=Path, default=None)
    p_lint = sub.add_parser("lint", help="Run per-tag security sanitizer and clean-room leak scanner on an HTML file")
    p_lint.add_argument("--file", type=Path, required=True)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    try:
        if args.config_json is None:
            raise ConfigRefusal("CONFIG_REQUIRED", "--config-json is required")
        resolved = resolve_locked_config(
            args.config_json,
            args.input_json,
            args.manual_set,
            expected_kind=EXPECTED_KIND,
            allow_new_top_keys=(),
        )
        cfg = load_studio_config(resolved)
        if args.cmd == "contract":
            with ArtifactEngine(cfg, jsonl_path=args.jsonl_log) as eng:
                assert eng.component_registry is not None
                out = {
                    "ok": True,
                    "schema_version": cfg["schema_version"],
                    "kind": cfg["kind"],
                    "config_digest": eng.status_report()["config_digest"],
                    "security_locked_keys": list(cfg["security_locked_keys"]),
                    "components": list(eng.component_registry.list_component_ids()),
                    "class_flow_engine": "patchwork_os.class_flow.FlowComponentBase",
                }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        if args.cmd == "showcase":
            with ArtifactEngine(cfg, jsonl_path=args.jsonl_log) as eng:
                assert eng.synthetic is not None
                seed = int(args.seed if args.seed is not None else cfg.get("synthetic_seed", 202701))
                payload = eng.synthetic.generate(seed=seed)
                html_text, md_text, receipt = eng.render_studio_document(payload)
                md_path = args.md_out if args.md_out is not None else args.out.with_suffix(".md")
                eng.write_atomic(html_text, args.out, md_text, md_path)
                receipt["out_html"] = args.out.as_posix()
                receipt["out_md"] = md_path.as_posix()
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
            return 0

        if args.cmd == "build":
            if not args.studio_input.is_file():
                raise ArtifactRefusal("ART_REFUSE_INPUT_ABSENT", pointer=args.studio_input.as_posix())
            payload = json.loads(args.studio_input.read_text(encoding="utf-8"))
            with ArtifactEngine(cfg, jsonl_path=args.jsonl_log) as eng:
                html_text, md_text, receipt = eng.render_studio_document(payload)
                md_path = args.md_out if args.md_out is not None else args.out.with_suffix(".md")
                eng.write_atomic(html_text, args.out, md_text, md_path)
                receipt["out_html"] = args.out.as_posix()
                receipt["out_md"] = md_path.as_posix()
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
            return 0

        if args.cmd == "lint":
            if not args.file.is_file():
                raise ArtifactRefusal("ART_REFUSE_FILE_ABSENT", pointer=args.file.as_posix())
            html_text = args.file.read_text(encoding="utf-8")
            with ArtifactSanitizer("LintSanitizer", config=cfg, jsonl_path=args.jsonl_log) as san:
                san_res = san.audit_html(html_text)
            with CleanRoomLeakScanner("LintCleanRoom", config=cfg.get("cleanroom") or {}, jsonl_path=args.jsonl_log) as scn:
                cr_res = scn.scan_text(html_text, pointer=args.file.name)
            print(json.dumps({"ok": True, "file": args.file.as_posix(), "sanitizer": san_res, "cleanroom": cr_res}, ensure_ascii=False, indent=2))
            return 0

        return 1
    except (ConfigRefusal, ArtifactRefusal, ValueError, OSError) as exc:
        code = getattr(exc, "code", "ART_REFUSE_ERROR")
        err_obj: dict[str, Any] = {"ok": False, "code": code, "reason": str(exc)}
        print(json.dumps(err_obj, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
