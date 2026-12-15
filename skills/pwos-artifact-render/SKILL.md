---
name: pwos-artifact-render
alias: artifact-render
description: Standalone silent offline HTML visual brief renderer with Attention-Recovery Rail, telemetry cards, native SVG ROI comparison, and allowlist lint.
category: visualization-and-reporting
tier: tier-2-methodology-shim
paradigms:
  - config-input-override
  - offline-self-contained
  - visual-vla-verified
---

# Patchwork-OS Standalone Visual Artifact Renderer (pwos-artifact-render)

## Overview

This generalized procedure renders high-density, attention-recovery-friendly visual briefs as single-file offline HTML documents using strict `config.json < input.json < --set` precedence, enforcing a visual-only HTML/SVG tag allowlist and zero external network dependencies.

## Invariants

- Rendering enforces `silent_visual_only: true` and a default-deny visual HTML/SVG tag allowlist, rejecting unknown schema keys and non-visual tags fail-closed.
- Zero external HTTP/HTTPS scripts, stylesheets, or font fetches appear in rendered HTML output (`allow_external_network: false`).
- All structural SVG geometry obeys the dark-theme contrast floor (`>= #4A4A4A`, never low-contrast divider lines) and carries `role="img"` plus `aria-label`.
- Every tab updates the 3-field Attention-Recovery Rail (`CURRENT`, `NEXT CUE`, `CLAIM LIMIT`) atomically.
- Identical inputs produce byte-identical SHA-256 HTML outputs across repeated builds.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Prepare Sanitized Input and Config Layers

Author clean-room structured content in `input.json` (hero metadata, tab definitions, recovery rail records, KPI telemetry with epistemic evidence tags, ROI comparison options, tables, and peer disclosures) and pin design tokens in `config.json`.

### Stage 2: Build Deterministic Offline HTML

Invoke the standalone renderer with `--config`, `--input`, and optional non-locked `--set` overrides. Verify locked keys (`silent_visual_only`, `allow_external_network`) cannot be altered and confirm identical SHA-256 across two consecutive builds.

### Stage 3: Execute Static Allowlist and Accessibility Lint

Run the built-in `lint --json` gate to prove every emitted tag belongs to `ALLOWED_HTML_TAGS`, zero external asset URLs exist, ARIA tablist/tabpanel attributes are valid, and SVG stroke floors hold.

### Stage 4: Verify Pixels and Zero-JS-Error Runtime in Isolated Browser

Serve the generated HTML over an ephemeral loopback port (`127.0.0.1:0`), exercise every tab, ROI switcher, disclosure toggle, and desktop/mobile viewport in an isolated headless browser, verify zero console/page errors and zero horizontal overflow, and inspect captured PNG pixels directly.

## Artifacts and Verification Gates

- Rendered standalone HTML file with deterministic SHA-256 digest.
- Static lint JSON report (`status: CLEAN`, exit code 0).
- Isolated browser verification receipt (`console_errors: 0`, `page_errors: 0`, `overflow_px: 0`).
- Desktop (`1440x900`) and mobile (`390x844`) PNG screenshots inspected visually.

## Hard Boundaries

- Never copy personal, career, medical, financial, or employer-confidential text into reusable templates.
- Never add non-visual media playback tags or remote CDN links into the canonical visual brief template.
- Never declare visual verification passed without inspecting rendered browser screenshots.
