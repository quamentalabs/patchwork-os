# SPDX-License-Identifier: Apache-2.0
"""Plug-and-play interactive HTML/SVG artifact engine built on patchwork_os.class_flow."""
from __future__ import annotations

from .anonymizer import CleanRoomLeakScanner, SyntheticShowcaseGenerator
from .base import (
    ArtifactComponentBase,
    ArtifactComponentRegistry,
    ArtifactInitError,
    ArtifactRefusal,
    HtmlSerializer,
    Node,
)
from .components import (
    ButtonGroupComponent,
    CardComponent,
    ChipSetComponent,
    FormFieldComponent,
    KpiStripComponent,
    SvgChartComponent,
    TableComponent,
    TabsComponent,
    register_default_components,
)
from .engine import ArtifactEngine, load_studio_config
from .sanitizer import ArtifactSanitizer, SvgColorValidator, TagPolicyRegistry

__all__ = [
    "ArtifactComponentBase",
    "ArtifactComponentRegistry",
    "ArtifactEngine",
    "ArtifactInitError",
    "ArtifactRefusal",
    "ArtifactSanitizer",
    "ButtonGroupComponent",
    "CardComponent",
    "ChipSetComponent",
    "CleanRoomLeakScanner",
    "FormFieldComponent",
    "HtmlSerializer",
    "KpiStripComponent",
    "Node",
    "SvgChartComponent",
    "SvgColorValidator",
    "SyntheticShowcaseGenerator",
    "TableComponent",
    "TabsComponent",
    "TagPolicyRegistry",
    "load_studio_config",
    "register_default_components",
]
