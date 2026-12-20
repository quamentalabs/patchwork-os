# SPDX-License-Identifier: Apache-2.0
"""Verify generalized 26-category viz taxonomy and dual-format bilingual HTML <-> MD guide parity."""
from __future__ import annotations

import json
import re
from pathlib import Path

from patchwork_os import cli

REPO_ROOT = Path(__file__).resolve().parents[1]
TAX_CFG = REPO_ROOT / "config" / "artifact_viz_taxonomy.example.json"
TAX_DOC = REPO_ROOT / "docs" / "architecture" / "artifact-viz-taxonomy.md"
GUIDE_HTML = REPO_ROOT / "docs" / "guides" / "patchwork-os-install-and-architecture-guide.html"
GUIDE_MD = REPO_ROOT / "docs" / "guides" / "patchwork-os-install-and-architecture-guide.md"


def test_viz_taxonomy_has_26_unique_categories_and_contrast_floors() -> None:
    doc = json.loads(TAX_CFG.read_text(encoding="utf-8"))
    assert doc["kind"] == "pwos-artifact-viz-taxonomy"
    assert doc["default_bilingual_language"] == "en"
    assert doc["contrast_floors"]["svg_structural_stroke_min_hex"] == "#4A4A4A"
    ids = [c["id"] for fam in doc["families"] for c in fam["categories"]]
    assert len(ids) == len(set(ids)) == 26
    md = TAX_DOC.read_text(encoding="utf-8")
    for cid in ids:
        assert f"`{cid}`" in md


def test_bilingual_guide_html_and_markdown_mirror_parity() -> None:
    html = GUIDE_HTML.read_text(encoding="utf-8")
    md = GUIDE_MD.read_text(encoding="utf-8")

    # English default + ENG/KOR toggle + zero Hangul visible in English mode + zero external CDN links
    assert 'lang="en" data-lang="en"' in html
    assert 'id="lang-btn"' in html
    assert "LANG: ENG · Switch to KOR" in html and "ENG로 전환" in html
    assert "https://" not in html and "http://" not in html
    # Strip <script> blocks and <span class="ko">...</span> blocks: zero Hangul may leak into English mode!
    en_visible = re.sub(r"<script\b.*?</script>", "", html, flags=re.S)
    en_visible = re.sub(r'<span class="ko">.*?</span>', "", en_visible, flags=re.S)
    assert re.search(r"[\uac00-\ud7a3]", en_visible) is None, "Hangul leaked into English default view"

    # 6+ exact native SVG diagrams with unique data-diagram-id and no var(--line) strokes inside SVG
    diag_ids = re.findall(r'data-diagram-id="([^"]+)"', html)
    assert len(diag_ids) >= 6 and len(diag_ids) == len(set(diag_ids))
    assert "pwos-brownfield-4phase" in diag_ids
    for svg_block in re.findall(r"<svg\b.*?</svg>", html, re.S):
        assert 'role="img"' in svg_block
        assert 'aria-label="' in svg_block
        assert "var(--line)" not in svg_block

    # Every brownfield archetype B1..B12 appears in BOTH HTML and Markdown mirrors
    for idx in range(1, 13):
        bid = f"B{idx}"
        assert bid in html, bid
        assert f"**{bid}**" in md, bid

    # Every delegated CLI subsystem appears in BOTH HTML and Markdown mirrors
    for sub in cli.DELEGATED_COMMANDS:
        token = f"pwos {sub}"
        assert token in html, token
        assert token in md, token

    # All 4 target OSes appear in BOTH HTML and Markdown mirrors
    for os_tok in ("Windows", "WSL2", "macOS", "Linux"):
        assert os_tok in html, os_tok
        assert os_tok in md, os_tok
