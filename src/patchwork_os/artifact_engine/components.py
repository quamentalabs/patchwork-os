# SPDX-License-Identifier: Apache-2.0
"""Plug-and-play ArtifactComponentBase implementations covering all interactive studio primitives."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..class_flow import ComponentRegistry, FlowContext
from .base import ArtifactComponentBase, ArtifactComponentRegistry, ArtifactRefusal, Node

_SVG_NS = "http://www.w3.org/2000/svg"
_ALLOWED_HUES = frozenset({"primary", "me", "be", "fe", "ai"})


class TabsComponent(ArtifactComponentBase):
    """Sticky 8-tab navigation bar with hash sync, keyboard navigation, and panel mount."""

    component_id = "tabs"
    props_schema = {
        "required": ("id", "tabs"),
        "allowed": ("id", "tabs", "active_tab"),
    }

    def render(self, ctx: FlowContext, props: Mapping[str, Any], *, pointer: str = "") -> Node:
        self.validate(props, pointer=pointer)
        tabs = props["tabs"]
        if not isinstance(tabs, Sequence) or not tabs:
            raise ArtifactRefusal("ART_REFUSE_TABS_EMPTY", component_id=self.component_id, pointer=pointer)
        active = str(props.get("active_tab") or tabs[0]["id"])
        buttons: list[Node] = []
        for idx, tab in enumerate(tabs):
            tid = str(tab["id"])
            label = str(tab["label"])
            hue = str(tab.get("hue") or "primary")
            if hue not in _ALLOWED_HUES:
                raise ArtifactRefusal("ART_REFUSE_INVALID_HUE", component_id=self.component_id, pointer=f"{pointer}.tabs[{idx}]")
            is_active = tid == active
            buttons.append(
                Node(
                    "button",
                    {
                        "type": "button",
                        "id": f"tab-btn-{tid}",
                        "class": f"tab-pill hue-{hue}" + (" active" if is_active else ""),
                        "role": "tab",
                        "aria-selected": "true" if is_active else "false",
                        "aria-controls": f"panel-{tid}",
                        "data-tab-target": tid,
                        "tabindex": "0" if is_active else "-1",
                    },
                    (label,),
                )
            )
        return Node(
            "nav",
            {"id": str(props["id"]), "class": "tab-bar", "role": "tablist", "aria-label": "Studio Sections"},
            tuple(buttons),
        )


class CardComponent(ArtifactComponentBase):
    """Hue-coded dark card with eyebrow, title, lead prose, callout, optional <details> accordion, and slot children."""

    component_id = "card"
    props_schema = {
        "required": ("id", "title"),
        "allowed": ("id", "eyebrow", "title", "body", "hue", "callout", "details", "children_nodes", "class_extra"),
    }

    def render(self, ctx: FlowContext, props: Mapping[str, Any], *, pointer: str = "") -> Node:
        self.validate(props, pointer=pointer)
        hue = str(props.get("hue") or "primary")
        if hue not in _ALLOWED_HUES:
            raise ArtifactRefusal("ART_REFUSE_INVALID_HUE", component_id=self.component_id, pointer=pointer)
        kids: list[Node] = []
        if props.get("eyebrow"):
            kids.append(Node("div", {"class": "eyebrow"}, (str(props["eyebrow"]),)))
        kids.append(Node("h2", {"class": "card-title"}, (str(props["title"]),)))
        if props.get("body"):
            kids.append(Node("p", {"class": "card-body"}, (str(props["body"]),)))
        if props.get("callout"):
            kids.append(Node("aside", {"class": "callout"}, (str(props["callout"]),)))
        for child in props.get("children_nodes") or ():
            if isinstance(child, Node):
                kids.append(child)
        details = props.get("details")
        if isinstance(details, Mapping) and details.get("summary"):
            det_kids: list[Node] = [Node("summary", {}, (str(details["summary"]),))]
            for para in details.get("paragraphs") or ():
                det_kids.append(Node("p", {}, (str(para),)))
            kids.append(Node("details", {"class": "accordion"}, tuple(det_kids)))
        cls_extra = f" {props['class_extra']}" if props.get("class_extra") else ""
        return Node("article", {"id": str(props["id"]), "class": f"card hue-{hue}{cls_extra}"}, tuple(kids))


class KpiStripComponent(ArtifactComponentBase):
    """Reactive KPI strip with declarative data-kpi-key bindings updated live by StateGraph JS."""

    component_id = "kpi_strip"
    props_schema = {
        "required": ("id", "items"),
        "allowed": ("id", "items"),
    }

    def render(self, ctx: FlowContext, props: Mapping[str, Any], *, pointer: str = "") -> Node:
        self.validate(props, pointer=pointer)
        cards: list[Node] = []
        for idx, item in enumerate(props["items"]):
            hue = str(item.get("hue") or "primary")
            if hue not in _ALLOWED_HUES:
                raise ArtifactRefusal("ART_REFUSE_INVALID_HUE", component_id=self.component_id, pointer=f"{pointer}[{idx}]")
            kkey = str(item.get("kpi_key") or f"kpi_{idx}")
            cards.append(
                Node(
                    "div",
                    {"class": f"kpi-card hue-{hue}", "data-kpi-card": kkey},
                    (
                        Node("div", {"class": "kpi-label"}, (str(item["label"]),)),
                        Node("div", {"class": "kpi-value", "data-kpi-val": kkey}, (str(item["value"]),)),
                        Node("div", {"class": "kpi-sub", "data-kpi-sub": kkey}, (str(item.get("sub") or ""),)),
                    ),
                )
            )
        return Node("section", {"id": str(props["id"]), "class": "kpi-strip", "aria-label": "Key Metrics"}, tuple(cards))


class TableComponent(ArtifactComponentBase):
    """Swipeable dark table supporting row selection, live search filtering, and cross-tab active-row highlight."""

    component_id = "table"
    props_schema = {
        "required": ("id", "headers", "rows"),
        "allowed": ("id", "caption", "headers", "rows", "table_role", "empty_message"),
    }

    def render(self, ctx: FlowContext, props: Mapping[str, Any], *, pointer: str = "") -> Node:
        self.validate(props, pointer=pointer)
        headers = props["headers"]
        rows = props["rows"]
        head_cells = tuple(Node("th", {"scope": "col"}, (str(h),)) for h in headers)
        body_rows: list[Node] = []
        for idx, row in enumerate(rows):
            if isinstance(row, Mapping):
                cells = row.get("cells") or ()
                rattrs: dict[str, Any] = {}
                for attr_k in ("data-row-id", "data-plan-id", "data-month", "data-category", "data-search-text", "class"):
                    if attr_k in row and row[attr_k] is not None:
                        rattrs[attr_k] = str(row[attr_k])
            else:
                cells = row
                rattrs = {}
            td_nodes = tuple(Node("td", {}, (str(c),)) for c in cells)
            body_rows.append(Node("tr", rattrs, td_nodes))
        table_attrs: dict[str, Any] = {"id": str(props["id"]), "class": "data-table"}
        if props.get("table_role"):
            table_attrs["data-table-role"] = str(props["table_role"])
        children: list[Node] = [
            Node("table", table_attrs, (Node("thead", {}, (Node("tr", {}, head_cells),)), Node("tbody", {}, tuple(body_rows))))
        ]
        if props.get("empty_message"):
            children.append(
                Node(
                    "div",
                    {
                        "id": f"{props['id']}-empty",
                        "class": "table-empty",
                        "hidden": True,
                        "role": "status",
                        "aria-live": "polite",
                    },
                    (str(props["empty_message"]),),
                )
            )
        return Node("div", {"class": "tablewrap"}, tuple(children))


class FormFieldComponent(ArtifactComponentBase):
    """Unified declarative form field supporting range (with output & ticks), number, checkbox, search, and select."""

    component_id = "form_field"
    props_schema = {
        "required": ("id", "field_type", "label", "bind_key"),
        "allowed": (
            "id", "field_type", "label", "bind_key", "value", "min", "max", "step",
            "placeholder", "options", "ticks", "output_suffix", "checked",
        ),
    }

    def render(self, ctx: FlowContext, props: Mapping[str, Any], *, pointer: str = "") -> Node:
        self.validate(props, pointer=pointer)
        ftype = str(props["field_type"]).lower()
        fid = str(props["id"])
        bkey = str(props["bind_key"])
        label = str(props["label"])

        if ftype == "select":
            opts = props.get("options") or ()
            cur_val = str(props.get("value") or "")
            opt_nodes = tuple(
                Node(
                    "option",
                    {"value": str(o["value"]), "selected": True if str(o["value"]) == cur_val else None},
                    (str(o["label"]),),
                )
                for o in opts
            )
            return Node(
                "div",
                {"class": "ctrl-field"},
                (
                    Node("label", {"for": fid, "class": "ctrl-label"}, (label,)),
                    Node("select", {"id": fid, "class": "ctrl-select", "data-bind": bkey}, opt_nodes),
                ),
            )

        if ftype == "checkbox":
            return Node(
                "label",
                {"for": fid, "class": "ctrl-check"},
                (
                    Node(
                        "input",
                        {
                            "id": fid,
                            "type": "checkbox",
                            "data-bind": bkey,
                            "checked": True if props.get("checked") else None,
                        },
                    ),
                    Node("span", {}, (label,)),
                ),
            )

        if ftype == "range":
            val = props.get("value", 6)
            suffix = str(props.get("output_suffix") or "")
            kids: list[Node] = [
                Node(
                    "div",
                    {"class": "ctrl-head"},
                    (
                        Node("label", {"for": fid, "class": "ctrl-label"}, (label,)),
                        Node("output", {"id": f"{fid}-out", "for": fid, "class": "ctrl-out", "data-out-for": bkey}, (f"{val}{suffix}",)),
                    ),
                ),
                Node(
                    "input",
                    {
                        "id": fid,
                        "type": "range",
                        "class": "ctrl-range",
                        "min": str(props.get("min", 1)),
                        "max": str(props.get("max", 12)),
                        "step": str(props.get("step", 1)),
                        "value": str(val),
                        "data-bind": bkey,
                    },
                ),
            ]
            ticks = props.get("ticks") or ()
            if ticks:
                tick_btns = tuple(
                    Node(
                        "button",
                        {
                            "type": "button",
                            "class": "tick-btn" + (" active" if str(t["value"]) == str(val) else ""),
                            "data-tick-bind": bkey,
                            "data-tick-val": str(t["value"]),
                        },
                        (str(t["label"]),),
                    )
                    for t in ticks
                )
                kids.append(Node("div", {"class": "tick-row", "role": "group", "aria-label": f"{label} quick jumps"}, tick_btns))
            return Node("div", {"class": "ctrl-field ctrl-field-range"}, tuple(kids))

        if ftype in ("number", "search", "text"):
            attrs: dict[str, Any] = {
                "id": fid,
                "type": ftype,
                "class": f"ctrl-input ctrl-{ftype}",
                "value": str(props.get("value") if props.get("value") is not None else ""),
                "data-bind": bkey,
                "autocomplete": "off",
            }
            if props.get("placeholder"):
                attrs["placeholder"] = str(props["placeholder"])
            if ftype == "number":
                if props.get("min") is not None:
                    attrs["min"] = str(props["min"])
                if props.get("max") is not None:
                    attrs["max"] = str(props["max"])
                if props.get("step") is not None:
                    attrs["step"] = str(props["step"])
            return Node(
                "div",
                {"class": "ctrl-field"},
                (
                    Node("label", {"for": fid, "class": "ctrl-label"}, (label,)),
                    Node("input", attrs),
                ),
            )

        raise ArtifactRefusal("ART_REFUSE_UNSAFE_INPUT_TYPE", component_id=self.component_id, pointer=f"{pointer}.{ftype}")


class ButtonGroupComponent(ArtifactComponentBase):
    """Segmented mode buttons, quick action presets, or cross-tab data-goto navigation buttons."""

    component_id = "button_group"
    props_schema = {
        "required": ("id", "buttons"),
        "allowed": ("id", "label", "bind_key", "active_value", "buttons", "kind"),
    }

    def render(self, ctx: FlowContext, props: Mapping[str, Any], *, pointer: str = "") -> Node:
        self.validate(props, pointer=pointer)
        bkey = props.get("bind_key")
        active = str(props.get("active_value") or "")
        kind = str(props.get("kind") or "segmented")
        btns: list[Node] = []
        for b in props["buttons"]:
            val = str(b.get("value") or "")
            attrs: dict[str, Any] = {"type": "button", "class": f"seg-btn seg-{kind}"}
            if kind == "goto" and b.get("goto"):
                attrs["data-goto"] = str(b["goto"])
            elif kind == "preset" and b.get("preset"):
                attrs["data-chip-preset"] = str(b["preset"])
            elif bkey:
                is_act = val == active
                attrs["data-seg-bind"] = str(bkey)
                attrs["data-seg-val"] = val
                attrs["aria-pressed"] = "true" if is_act else "false"
                if is_act:
                    attrs["class"] += " active"
            btns.append(Node("button", attrs, (str(b["label"]),)))
        kids: list[Node] = []
        if props.get("label"):
            kids.append(Node("span", {"class": "ctrl-label"}, (str(props["label"]),)))
        kids.append(Node("div", {"class": "btn-row", "role": "group"}, tuple(btns)))
        return Node("div", {"id": str(props["id"]), "class": "btn-group-wrap"}, tuple(kids))


class ChipSetComponent(ArtifactComponentBase):
    """Toggleable cross-out plan chips with min_selected >= 1 guard, aria-live toast, and quick presets."""

    component_id = "chip_set"
    props_schema = {
        "required": ("id", "chips"),
        "allowed": ("id", "chips", "min_selected", "presets"),
    }

    def render(self, ctx: FlowContext, props: Mapping[str, Any], *, pointer: str = "") -> Node:
        self.validate(props, pointer=pointer)
        min_sel = max(1, int(props.get("min_selected", 1)))
        chip_nodes: list[Node] = []
        for ch in props["chips"]:
            cid = str(ch["id"])
            visible = bool(ch.get("visible", True))
            hue = str(ch.get("hue") or "primary")
            chip_nodes.append(
                Node(
                    "button",
                    {
                        "type": "button",
                        "id": f"chip-{cid}",
                        "class": f"plan-chip hue-{hue}" + ("" if visible else " crossed-out"),
                        "aria-pressed": "true" if visible else "false",
                        "data-chip-plan": cid,
                        "data-chip-group": str(ch.get("group") or "all"),
                    },
                    (str(ch["label"]),),
                )
            )
        preset_nodes: list[Node] = []
        for p in props.get("presets") or ():
            preset_nodes.append(
                Node(
                    "button",
                    {
                        "type": "button",
                        "class": "preset-btn",
                        "data-chip-preset": str(p["id"]),
                    },
                    (str(p["label"]),),
                )
            )
        kids: list[Node] = [Node("div", {"class": "chip-list"}, tuple(chip_nodes))]
        if preset_nodes:
            kids.append(Node("div", {"class": "preset-row"}, tuple(preset_nodes)))
        kids.append(
            Node(
                "div",
                {
                    "id": f"{props['id']}-guard-toast",
                    "class": "guard-toast",
                    "role": "status",
                    "aria-live": "polite",
                },
                ("",),
            )
        )
        return Node(
            "div",
            {"id": str(props["id"]), "class": "chip-set", "data-min-selected": str(min_sel)},
            tuple(kids),
        )


class SvgChartComponent(ArtifactComponentBase):
    """Zero-CDN native SVG exact-geometry chart container (all strokes >= #4A4A4A)."""

    component_id = "svg_chart"
    props_schema = {
        "required": ("id", "chart_kind", "diagram_id", "aria_label"),
        "allowed": ("id", "chart_kind", "diagram_id", "aria_label", "caption", "view_box", "initial_svg_nodes"),
    }

    def render(self, ctx: FlowContext, props: Mapping[str, Any], *, pointer: str = "") -> Node:
        self.validate(props, pointer=pointer)
        vb = str(props.get("view_box") or "0 0 760 320")
        initial_nodes = tuple(props.get("initial_svg_nodes") or ())
        svg = Node(
            "svg",
            {
                "id": str(props["id"]),
                "class": "diag",
                "xmlns": _SVG_NS,
                "role": "img",
                "aria-label": str(props["aria_label"]),
                "viewBox": vb,
                "preserveAspectRatio": "xMidYMid meet",
                "data-exact-diagram": "true",
                "data-diagram-id": str(props["diagram_id"]),
                "data-chart-kind": str(props["chart_kind"]),
            },
            initial_nodes,
        )
        kids: list[Node] = [svg]
        if props.get("caption"):
            kids.append(Node("figcaption", {"class": "fig-cap"}, (str(props["caption"]),)))
        return Node("figure", {"class": "chart-figure"}, tuple(kids))


def register_default_components(
    registry: ArtifactComponentRegistry,
    *,
    config: Mapping[str, Any] | None = None,
    jsonl_path: Any = None,
) -> ArtifactComponentRegistry:
    """Register all 8 plug-and-play artifact components into a shared ComponentRegistry."""
    cf_reg: ComponentRegistry = registry.class_flow_registry
    for cls in (
        TabsComponent,
        CardComponent,
        KpiStripComponent,
        TableComponent,
        FormFieldComponent,
        ButtonGroupComponent,
        ChipSetComponent,
        SvgChartComponent,
    ):
        registry.register(cls(config=config, registry=cf_reg, jsonl_path=jsonl_path))
    return registry
