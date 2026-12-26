---
name: pwos-artifact-render
alias: artifact-render
description: Build and lint self-contained dark-theme standalone HTML artifacts and 1:1 mirror-parity Markdown companions across all 26 visualization categories, with bilingual ENG/KOR toggle (default ENG) and exact native SVG geometry checks.
category: visualization-and-reporting
tier: tier-2-methodology-shim
paradigms:
  - workflow
  - dual-format-mirror-parity
  - native-svg-exact-geometry
---

# Patchwork-OS Dual-Format Artifact Render (pwos-artifact-render)

## Overview

Generates portable, zero-CDN standalone HTML artifacts paired with 1:1 mirror-parity Markdown
documents using the 7-family, 26-category visualization taxonomy in
`config/artifact_viz_taxonomy.example.json` and `docs/architecture/artifact-viz-taxonomy.md`.
Reference dual-format exemplar: `docs/guides/patchwork-os-install-and-architecture-guide.html`
and `docs/guides/patchwork-os-install-and-architecture-guide.md`.

### Plug-and-Play `LoggableBase` Interactive Studio (`pwos artifact-studio`)

For rich multi-tab interactive decision studios (sliders, numeric/checkbox/search inputs,
dropdown `<select>` menus, segmented toggles, cross-out chips with empty-selection guards,
swipeable tables, `<details>` accordions, and reactive zero-CDN SVG charts), use the canonical
`LoggableBase`/`FlowComponentBase` modular engine (`src/patchwork_os/artifact_engine/`):

```text
pwos artifact-studio --config-json config/artifact_studio.example.json contract
pwos artifact-studio --config-json config/artifact_studio.example.json showcase --out examples/pwos_artifact/synthetic_8tab_decision_studio.html
pwos artifact-studio --config-json config/artifact_studio.example.json lint --file examples/pwos_artifact/synthetic_8tab_decision_studio.html
```

Reference 8-tab synthetic showcase: `examples/pwos_artifact/synthetic_8tab_decision_studio.html`
and 1:1 Markdown companion `examples/pwos_artifact/synthetic_8tab_decision_studio.md`.

## Invariants

- Dark-surface contrast floors are mandatory: structural SVG strokes >= `#4A4A4A` (never `var(--line)`), SVG container border `#2E2E2E`, code block border >= `#3E3E3E`, emphasized dashed callout `#D4D4D4`.
- Meaning-bearing native diagrams declare `class="diag"`, `role="img"`, non-empty `aria-label`, `viewBox`, `preserveAspectRatio`, `data-exact-diagram="true"`, and unique `data-diagram-id`.
- Bilingual portable guides default to English (`data-lang="en"`) with an accessible instant `<ENG / KOR>` toggle button (`aria-pressed`).
- Every standalone HTML artifact ships beside a 1:1 mirror-parity Markdown companion containing matching tables, OS commands, and structural summaries.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Select Visualization Primitives from the 26-Category Taxonomy

Choose chart, schedule, topology, logic-flow, matrix, and interactive primitives from `config/artifact_viz_taxonomy.example.json` so every claim matches an exact visual form and deterministic Markdown projection.

### Stage 2: Render Zero-CDN Standalone HTML with ENG-Default Bilingual Toggle

Generate a single self-contained HTML file with explicit dark-surface CSS tokens, native `<svg class="diag">` geometry, keyboard-accessible tabs, and `<ENG / KOR>` language switching defaulting to English.

### Stage 3: Emit 1:1 Mirror-Parity Markdown Companion

Produce the companion `.md` file carrying identical OS install matrices (`Windows`, `WSL2`, `macOS`, `Linux`), subsystem registries, quantitative tables, and bilingual summaries.

### Stage 4: Execute Static Parity, Contrast, and Clean-Room Verification

Run `pytest tests/test_guide_and_viz_taxonomy.py`, verify zero external CDN URLs, zero `var(--line)` SVG strokes, unique diagram IDs, and byte-identical `resource-mirror check`.

## Artifacts and Verification Gates

- Standalone offline HTML artifact (`docs/guides/patchwork-os-install-and-architecture-guide.html`).
- 1:1 mirror-parity Markdown companion (`docs/guides/patchwork-os-install-and-architecture-guide.md`).
- 26-category taxonomy config (`config/artifact_viz_taxonomy.example.json`) and test receipt (`tests/test_guide_and_viz_taxonomy.py`).

## Hard Boundaries

- Never publish unrendered raw diagram mocks or external-CDN-dependent standalone guides.
- Never omit the Markdown parity companion or leave broken contrast strokes inside `<svg>`.
- Never include host-specific private paths or non-clean-room terms in published artifacts.
