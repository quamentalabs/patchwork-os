# SPDX-License-Identifier: Apache-2.0
"""Base AST, safe HTML serializer, refusals, and plug-and-play component registry on FlowComponentBase."""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ..class_flow import ComponentRegistry, FlowComponentBase, FlowContext

_VOID_TAGS = frozenset({"meta", "br", "hr", "input"})
_SAFE_ID_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.:-]{0,95}$")
_SAFE_ATTR_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_:-]{0,63}$")


class ArtifactRefusal(ValueError):
    """Fail-closed contract refusal with deterministic code; never echoes sensitive content."""

    def __init__(self, code: str, *, component_id: str = "", pointer: str = "", detail: str = "") -> None:
        self.code = code
        self.component_id = component_id
        self.pointer = pointer
        self.detail = detail
        parts = [code]
        if component_id:
            parts.append(f"component={component_id}")
        if pointer:
            parts.append(f"pointer={pointer}")
        if detail:
            parts.append(detail)
        super().__init__(" | ".join(parts))

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": self.code,
            "component_id": self.component_id,
            "pointer": self.pointer,
            "detail": self.detail,
        }


class ArtifactInitError(ArtifactRefusal):
    """Raised when a FlowComponentBase lifecycle init returns False or unwinds."""


@dataclass(frozen=True)
class Node:
    """Typed HTML/SVG AST node; all string children are escaped by HtmlSerializer."""

    tag: str
    attrs: Mapping[str, str | bool | int | float | None] = field(default_factory=dict)
    children: Sequence[Node | str] = field(default_factory=tuple)
    raw_content: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.tag, str) or not self.tag.strip():
            raise ArtifactRefusal("ART_REFUSE_INVALID_TAG", detail="empty tag")


class HtmlSerializer:
    """Single canonical HTML/SVG/JSON-island serializer; enforces HTML escaping everywhere."""

    @staticmethod
    def escape_json_island(payload: Any) -> str:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return (
            raw.replace("&", "\\u0026")
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )

    @classmethod
    def render(cls, node: Node | str) -> str:
        if isinstance(node, str):
            return html.escape(node, quote=True)
        tag = node.tag
        attr_parts: list[str] = []
        for key, value in node.attrs.items():
            if value is None or value is False:
                continue
            if not _SAFE_ATTR_RE.fullmatch(key):
                raise ArtifactRefusal("ART_REFUSE_INVALID_ATTR", pointer=f"{tag}.{key}")
            if value is True:
                attr_parts.append(key)
            else:
                attr_parts.append(f'{key}="{html.escape(str(value), quote=True)}"')
        attr_str = (" " + " ".join(attr_parts)) if attr_parts else ""
        if tag in _VOID_TAGS and not node.children:
            return f"<{tag}{attr_str}>"
        if node.raw_content:
            inner = "".join(str(child) for child in node.children)
        else:
            inner = "".join(cls.render(child) for child in node.children)
        return f"<{tag}{attr_str}>{inner}</{tag}>"


class ArtifactComponentBase(FlowComponentBase):
    """Base plug-and-play artifact component inheriting LoggableBase via FlowComponentBase."""

    component_id: str = ""
    props_schema: Mapping[str, Any] = {}

    def __init__(
        self,
        name: str | None = None,
        *,
        config: Mapping[str, Any] | None = None,
        registry: ComponentRegistry | None = None,
        **logging: Any,
    ) -> None:
        declared_cid = self.component_id or type(self).__name__
        resolved = name or declared_cid
        super().__init__(resolved, config=config, registry=registry, **logging)
        self.component_id = declared_cid

    def validate(self, props: Mapping[str, Any], *, pointer: str = "") -> None:
        if not isinstance(props, Mapping):
            raise ArtifactRefusal(
                "ART_REFUSE_PROPS_INVALID",
                component_id=self.component_id,
                pointer=pointer,
                detail="props must be an object",
            )
        required = self.props_schema.get("required") or ()
        allowed = self.props_schema.get("allowed")
        for key in required:
            if key not in props or props[key] is None:
                raise ArtifactRefusal(
                    "ART_REFUSE_PROP_MISSING",
                    component_id=self.component_id,
                    pointer=f"{pointer}.{key}" if pointer else str(key),
                )
        if allowed is not None:
            unknown = sorted(set(props.keys()) - set(allowed))
            if unknown:
                raise ArtifactRefusal(
                    "ART_REFUSE_UNKNOWN_PROP",
                    component_id=self.component_id,
                    pointer=pointer,
                    detail=",".join(unknown),
                )
        dom_id = props.get("id")
        if dom_id is not None:
            if not isinstance(dom_id, str) or not _SAFE_ID_RE.fullmatch(dom_id):
                raise ArtifactRefusal(
                    "ART_REFUSE_INVALID_ID",
                    component_id=self.component_id,
                    pointer=f"{pointer}.id" if pointer else "id",
                )

    def render(self, ctx: FlowContext, props: Mapping[str, Any], *, pointer: str = "") -> Node:
        raise NotImplementedError


class ArtifactComponentRegistry:
    """Sealed plug-and-play registry backed by patchwork_os.class_flow.ComponentRegistry."""

    def __init__(self, inner: ComponentRegistry | None = None) -> None:
        self._inner = inner if inner is not None else ComponentRegistry()
        self._by_id: dict[str, ArtifactComponentBase] = {}
        self._sealed = False

    @property
    def class_flow_registry(self) -> ComponentRegistry:
        return self._inner

    @property
    def sealed(self) -> bool:
        return self._sealed

    def register(self, component: ArtifactComponentBase) -> ArtifactComponentBase:
        if self._sealed:
            raise ArtifactRefusal(
                "ART_REFUSE_REGISTRY_SEALED",
                component_id=component.component_id,
            )
        cid = component.component_id
        if not isinstance(cid, str) or not cid.strip():
            raise ArtifactRefusal("ART_REFUSE_COMPONENT_ID_INVALID")
        if cid in self._by_id:
            raise ArtifactRefusal("ART_REFUSE_DUP_COMPONENT", component_id=cid)
        if not component.ready:
            if not component.safe_initialize():
                raise ArtifactInitError("ART_REFUSE_INIT_FAILED", component_id=cid)
        self._by_id[cid] = component
        return component

    def seal(self) -> None:
        self._sealed = True

    def resolve(self, component_id: str, *, pointer: str = "") -> ArtifactComponentBase:
        comp = self._by_id.get(component_id)
        if comp is None:
            raise ArtifactRefusal(
                "ART_REFUSE_UNKNOWN_COMPONENT",
                component_id=str(component_id),
                pointer=pointer,
            )
        return comp

    def list_component_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._by_id.keys()))

    def status_all(self) -> dict[str, Any]:
        return self._inner.status_all()

    def shutdown_all(self) -> bool:
        ok = self._inner.shutdown_all()
        self._by_id.clear()
        self._sealed = False
        return ok
