# SPDX-License-Identifier: Apache-2.0
"""Per-tag security sanitizer and SVG contrast guard for interactive studio artifacts."""
from __future__ import annotations

import colorsys
import re
from html.parser import HTMLParser
from typing import Any, Mapping

from ..class_flow import FlowComponentBase
from .base import ArtifactRefusal, Node

_SVG_XMLNS = "http://www.w3.org/2000/svg"
_EXTERNAL_URL_RE = re.compile(r"(?:https?://|//)[a-zA-Z0-9._-]+", re.IGNORECASE)
_UNSAFE_URI_RE = re.compile(r"^\s*(?:javascript|vbscript|data\s*:\s*text/html)", re.IGNORECASE)
_INLINE_EVENT_RE = re.compile(r"^on[a-z]+$", re.IGNORECASE)
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGB_RE = re.compile(
    r"^rgba?\(\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)"
    r"(?:\s*,\s*([0-9]+(?:\.[0-9]+)?))?\s*\)$",
    re.IGNORECASE,
)
_HSL_RE = re.compile(
    r"^hsla?\(\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)%\s*,\s*([0-9]+(?:\.[0-9]+)?)%"
    r"(?:\s*,\s*([0-9]+(?:\.[0-9]+)?))?\s*\)$",
    re.IGNORECASE,
)

# Relative luminance floor corresponding to #4A4A4A on dark surfaces.
_MIN_STROKE_LUMINANCE = 0.0684


def _srgb_channel_lum(val_255: float) -> float:
    c = max(0.0, min(1.0, val_255 / 255.0))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


class SvgColorValidator:
    """Normalize hex/rgb/rgba/hsl/hsla colors and enforce structural stroke contrast >= #4A4A4A."""

    @staticmethod
    def parse_rgba(raw: str) -> tuple[float, float, float, float] | None:
        text = raw.strip()
        m_hex = _HEX_RE.fullmatch(text)
        if m_hex:
            h = m_hex.group(1)
            if len(h) == 3:
                return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), 1.0)
            if len(h) == 6:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0)
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16) / 255.0)
        m_rgb = _RGB_RE.fullmatch(text)
        if m_rgb:
            alpha = 1.0 if m_rgb.group(4) is None else float(m_rgb.group(4))
            return (float(m_rgb.group(1)), float(m_rgb.group(2)), float(m_rgb.group(3)), alpha)
        m_hsl = _HSL_RE.fullmatch(text)
        if m_hsl:
            h_deg = (float(m_hsl.group(1)) % 360.0) / 360.0
            s_val = max(0.0, min(1.0, float(m_hsl.group(2)) / 100.0))
            l_val = max(0.0, min(1.0, float(m_hsl.group(3)) / 100.0))
            r, g, b = colorsys.hls_to_rgb(h_deg, l_val, s_val)
            alpha = 1.0 if m_hsl.group(4) is None else float(m_hsl.group(4))
            return (r * 255.0, g * 255.0, b * 255.0, alpha)
        return None

    @classmethod
    def check_structural_stroke(cls, value: str, *, pointer: str = "") -> None:
        low = value.strip().lower()
        if not low or low in ("none", "transparent", "currentcolor"):
            return
        if "var(--line)" in low or low.startswith("var("):
            raise ArtifactRefusal("ART_REFUSE_LOW_CONTRAST_STROKE", pointer=pointer, detail="css-var-stroke")
        rgba = cls.parse_rgba(value)
        if rgba is None:
            raise ArtifactRefusal("ART_REFUSE_LOW_CONTRAST_STROKE", pointer=pointer, detail="unparseable-color")
        r, g, b, alpha = rgba
        if alpha < 0.999:
            raise ArtifactRefusal("ART_REFUSE_LOW_CONTRAST_STROKE", pointer=pointer, detail="alpha-below-1")
        lum = 0.2126 * _srgb_channel_lum(r) + 0.7152 * _srgb_channel_lum(g) + 0.0722 * _srgb_channel_lum(b)
        if lum + 1e-6 < _MIN_STROKE_LUMINANCE:
            raise ArtifactRefusal("ART_REFUSE_LOW_CONTRAST_STROKE", pointer=pointer, detail="luminance-below-floor")


class TagPolicyRegistry:
    """Default-deny per-tag HTML/SVG policy registry for interactive studio output."""

    GLOBAL_ATTRS = frozenset({
        "id", "class", "role", "tabindex", "title", "lang", "dir", "hidden",
    })
    ALLOWED_INPUT_TYPES = frozenset({"range", "number", "checkbox", "search", "text"})
    FORBIDDEN_TAGS = frozenset({
        "iframe", "object", "embed", "form", "link", "base",
        "foreignobject", "animate", "set", "textarea",
    })

    ALLOWED_TAGS: Mapping[str, frozenset[str]] = {
        "html": frozenset({"lang"}),
        "head": frozenset(),
        "meta": frozenset({"charset", "name", "content"}),
        "title": frozenset(),
        "style": frozenset(),
        "body": frozenset(),
        "main": frozenset(),
        "header": frozenset(),
        "nav": frozenset(),
        "section": frozenset(),
        "article": frozenset(),
        "aside": frozenset(),
        "footer": frozenset(),
        "div": frozenset(),
        "span": frozenset(),
        "h1": frozenset(),
        "h2": frozenset(),
        "h3": frozenset(),
        "h4": frozenset(),
        "p": frozenset(),
        "ul": frozenset(),
        "ol": frozenset(),
        "li": frozenset(),
        "strong": frozenset(),
        "b": frozenset(),
        "em": frozenset(),
        "small": frozenset(),
        "code": frozenset(),
        "pre": frozenset(),
        "br": frozenset(),
        "hr": frozenset(),
        "noscript": frozenset(),
        "a": frozenset({"href"}),
        "table": frozenset(),
        "thead": frozenset(),
        "tbody": frozenset(),
        "tfoot": frozenset(),
        "tr": frozenset(),
        "th": frozenset({"scope", "colspan", "rowspan"}),
        "td": frozenset({"colspan", "rowspan"}),
        "details": frozenset({"open"}),
        "summary": frozenset(),
        "figure": frozenset(),
        "figcaption": frozenset(),
        "label": frozenset({"for"}),
        "output": frozenset({"for", "name"}),
        "button": frozenset({"type", "disabled", "value"}),
        "input": frozenset({
            "type", "name", "value", "min", "max", "step", "checked",
            "placeholder", "autocomplete", "disabled", "readonly",
        }),
        "select": frozenset({"name", "disabled"}),
        "option": frozenset({"value", "selected"}),
        "script": frozenset({"type"}),
        "svg": frozenset({"xmlns", "viewBox", "viewbox", "preserveAspectRatio", "preserveaspectratio", "width", "height"}),
        "g": frozenset({"transform", "opacity"}),
        "defs": frozenset(),
        "pattern": frozenset({"width", "height", "patternUnits", "patternunits", "patternTransform", "patterntransform"}),
        "line": frozenset({"x1", "y1", "x2", "y2", "stroke", "stroke-width", "stroke-dasharray", "opacity"}),
        "rect": frozenset({"x", "y", "width", "height", "rx", "ry", "fill", "stroke", "stroke-width", "stroke-dasharray", "opacity"}),
        "circle": frozenset({"cx", "cy", "r", "fill", "stroke", "stroke-width", "opacity"}),
        "polygon": frozenset({"points", "fill", "stroke", "stroke-width", "opacity"}),
        "polyline": frozenset({"points", "fill", "stroke", "stroke-width", "stroke-dasharray", "opacity"}),
        "path": frozenset({"d", "fill", "stroke", "stroke-width", "stroke-dasharray", "stroke-linecap", "stroke-linejoin", "opacity"}),
        "text": frozenset({"x", "y", "dx", "dy", "fill", "font-size", "font-weight", "font-family", "text-anchor", "dominant-baseline", "opacity"}),
    }

    @classmethod
    def check_tag_and_attrs(cls, tag: str, attrs: Mapping[str, Any], *, pointer: str = "") -> None:
        tlow = tag.lower()
        if tlow in cls.FORBIDDEN_TAGS:
            raise ArtifactRefusal("ART_REFUSE_FORBIDDEN_TAG", pointer=pointer or tlow)
        allowed_extra = cls.ALLOWED_TAGS.get(tlow)
        if allowed_extra is None:
            raise ArtifactRefusal("ART_REFUSE_UNKNOWN_TAG", pointer=pointer or tlow)
        if tlow == "input":
            itype = str(attrs.get("type") or "").strip().lower()
            if itype not in cls.ALLOWED_INPUT_TYPES:
                raise ArtifactRefusal("ART_REFUSE_UNSAFE_INPUT_TYPE", pointer=pointer or f"input[{itype}]")
        for key, val in attrs.items():
            if val is None or val is False:
                continue
            klow = key.lower()
            if _INLINE_EVENT_RE.fullmatch(klow) or klow in ("formaction", "srcdoc", "style", "src"):
                raise ArtifactRefusal("ART_REFUSE_INLINE_HANDLER", pointer=f"{pointer}.{key}" if pointer else key)
            if not (
                klow in cls.GLOBAL_ATTRS
                or klow in allowed_extra
                or key in allowed_extra
                or klow.startswith("aria-")
                or klow.startswith("data-")
            ):
                raise ArtifactRefusal("ART_REFUSE_FORBIDDEN_ATTR", pointer=f"{pointer}.{key}" if pointer else f"{tlow}.{key}")
            sval = str(val)
            if _UNSAFE_URI_RE.search(sval):
                raise ArtifactRefusal("ART_REFUSE_UNSAFE_URI", pointer=f"{pointer}.{key}" if pointer else key)
            if klow == "href":
                if not sval.startswith("#"):
                    raise ArtifactRefusal("ART_REFUSE_NETWORK_REF", pointer=f"{pointer}.href")
            elif klow == "xmlns":
                if sval != _SVG_XMLNS:
                    raise ArtifactRefusal("ART_REFUSE_NETWORK_REF", pointer=f"{pointer}.xmlns")
            elif _EXTERNAL_URL_RE.search(sval):
                raise ArtifactRefusal("ART_REFUSE_NETWORK_REF", pointer=f"{pointer}.{key}")
            if klow == "stroke":
                SvgColorValidator.check_structural_stroke(sval, pointer=f"{pointer}.stroke")


class _HtmlAuditParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.seen_ids: set[str] = set()
        self.seen_diagram_ids: set[str] = set()
        self.in_style_or_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tlow = tag.lower()
        amap = {k: ("" if v is None else v) for k, v in attrs}
        TagPolicyRegistry.check_tag_and_attrs(tlow, amap, pointer=tlow)
        dom_id = amap.get("id", "").strip()
        if dom_id:
            if dom_id in self.seen_ids:
                raise ArtifactRefusal("ART_REFUSE_DUP_ID", pointer=dom_id)
            self.seen_ids.add(dom_id)
        if tlow == "svg" and "diag" in amap.get("class", "").split():
            if amap.get("role") != "img" or not amap.get("aria-label", "").strip():
                raise ArtifactRefusal("ART_REFUSE_SVG_CONTRACT", pointer=dom_id or "svg.diag")
            if not amap.get("viewbox", "").strip() or amap.get("data-exact-diagram") != "true":
                raise ArtifactRefusal("ART_REFUSE_SVG_CONTRACT", pointer=dom_id or "svg.diag")
            did = amap.get("data-diagram-id", "").strip()
            if not did or did in self.seen_diagram_ids:
                raise ArtifactRefusal("ART_REFUSE_SVG_CONTRACT", pointer=did or "svg.diag")
            self.seen_diagram_ids.add(did)
        if tlow in ("style", "script"):
            self.in_style_or_script = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("style", "script"):
            self.in_style_or_script = False

    def handle_data(self, data: str) -> None:
        if self.in_style_or_script:
            cleaned = data.replace(_SVG_XMLNS, "")
            if _EXTERNAL_URL_RE.search(cleaned):
                raise ArtifactRefusal("ART_REFUSE_NETWORK_REF", pointer="inline-style-or-script")


class ArtifactSanitizer(FlowComponentBase):
    """FlowComponentBase AST and serialized-HTML security sanitizer."""

    def audit_node(self, node: Node | str, *, seen_ids: set[str] | None = None, pointer: str = "root") -> None:
        if isinstance(node, str):
            return
        ids = seen_ids if seen_ids is not None else set()
        TagPolicyRegistry.check_tag_and_attrs(node.tag, node.attrs, pointer=pointer)
        dom_id = node.attrs.get("id")
        if isinstance(dom_id, str) and dom_id.strip():
            if dom_id in ids:
                raise ArtifactRefusal("ART_REFUSE_DUP_ID", pointer=dom_id)
            ids.add(dom_id)
        for idx, child in enumerate(node.children):
            self.audit_node(child, seen_ids=ids, pointer=f"{pointer}.{node.tag}[{idx}]")

    def audit_html(self, html_text: str) -> dict[str, Any]:
        with self.span("sanitizer.audit_html"):
            parser = _HtmlAuditParser()
            parser.feed(html_text)
            parser.close()
            self.log_event(
                "artifact.sanitizer.passed",
                unique_ids=len(parser.seen_ids),
                exact_diagrams=len(parser.seen_diagram_ids),
            )
            return {
                "ok": True,
                "unique_ids": len(parser.seen_ids),
                "exact_diagrams": len(parser.seen_diagram_ids),
            }
