# Patchwork-OS Canonical Standalone Visual Brief Template

Clean-room standalone offline HTML visual brief template enforcing a strict visual-only HTML/SVG tag allowlist (`silent_visual_only: true`, `allow_external_network: false`) with zero personal or employer-confidential data.

## Config Precedence

```text
config.json  <  input.json  <  explicit --set dotted.key=value overrides
```

Security-locked keys (`schema_version`, `kind`, `security_locked_keys`, `silent_visual_only`, `allow_external_network`) cannot be overridden by `input.json` or `--set`.

## Commands

```sh
python -X utf8 -B -m patchwork_os.artifact_renderer contract
python -X utf8 -B -m patchwork_os.artifact_renderer build --config templates/canonical-visual-brief/config.json --input templates/canonical-visual-brief/input.json --out brief.html
python -X utf8 -B -m patchwork_os.artifact_renderer lint --file brief.html --json
```

## Visual and Accessibility Architecture

- **Hero Banner**: Radial accent ring, capsule metadata, balanced heading, pill tags.
- **Attention-Recovery Rail**: Atomic 3-field strip (`CURRENT`, `NEXT CUE`, `CLAIM LIMIT`) synced per tab.
- **Sticky Tab Navigation**: ARIA `tablist`/`tabpanel`, keyboard arrows/Home/End, `#hash` deep-link, 2-column mobile grid.
- **Silent Visual Focus Controls**: Expand/Collapse disclosures and silent bilingual reading filter (`KO+EN` / `KO` / `EN`).
- **Offline Native SVG ROI Decision Widget**: Pure-DOM SVG score gauge, 5-axis radar comparison, weighted ROI stacked bar, diverging delta chart, and 2x3 trade-off tiles with structural stroke floor `>= #4A4A4A`.
