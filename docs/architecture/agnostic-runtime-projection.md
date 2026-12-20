# Agnostic Runtime Projection & Zero-Truncation Architecture

## Problem

When one repository serves multiple coding-agent runtimes across Windows, Linux, and macOS, two structural failures emerge:
1. **Single-runtime SSoT drift**: Adopting one runtime's private customization conventions breaks discovery or frontmatter behavior on sibling runtimes.
2. **Silent tail truncation**: Repeating verbose rationale and cross-runtime boilerplate inside every projected rule pushes instruction files past narrower runtime context limits (~24 KB), silently clipping the newest trailing rules.

## Four-Layer Agnostic Architecture

1. **L1 — Neutral SSoT**: Human and automated edits touch only neutral JSON/Markdown sources (`host-rules`, `hook-registry`, `skills/*/SKILL.md`).
2. **L2 — Runtime Customization Matrix**: `config/runtime-customization-matrix.example.json` declares per-runtime byte ceilings, skill caps, frontmatter compatibility, and `@`-import behavior in one validated schema (`patchwork_os.runtime_matrix`).
3. **L3 — Compact Projector + Byte-Cap Gate**: Projected blocks emit compact, honest per-runtime enforcement statements and link to a full provenance ledger for extended rationale. `check_projection_byte_budget()` fails closed (`PROJECTION_OVER_BUDGET`) whenever any runtime block exceeds `common_denominator_rule_bytes`.
4. **L4 — Runtime Manuals as Constraint Inputs Only**: Vendor-specific runtime documentation informs matrix bounds but never overrides the neutral SSoT.
