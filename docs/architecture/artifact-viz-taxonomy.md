# Patchwork-OS Artifact Visualization & Mirror-Parity Taxonomy (26 Categories)

Generalized visualization catalog (`config/artifact_viz_taxonomy.example.json`) defining **7 families
and 26 reusable visual and interactive primitives** for self-contained standalone HTML artifacts
and their 1:1 mirror-parity Markdown companions.

## Shared Design & Parity Invariants

1. **Zero-CDN Self-Contained HTML**: Every standalone HTML artifact works completely offline with
   explicit dark-surface tokens (`#0A0A0A` ground, `#111111` card, `#161616` code), system font stacks,
   and no mandatory external network dependencies.
2. **Dark-Surface Contrast Floors**: SVG structural strokes `>= #4A4A4A` (never `var(--line)`),
   SVG container border `#2E2E2E`, code block border `>= #3E3E3E`, dashed callout `#D4D4D4`.
3. **Exact Native Geometry**: Meaning-bearing diagrams use `<svg class="diag" role="img"
   aria-label="..." viewBox="..." preserveAspectRatio="xMidYMid meet" data-exact-diagram="true"
   data-diagram-id="...">`.
4. **Bilingual `<ENG / KOR>` Toggle Defaulting to `en`**: Portable installation and architecture
   guides render in **English (`en`) by default** and expose an instant `<ENG / KOR>` toggle button
   updating every label, heading, table header, callout, and diagram caption without page reload.
5. **Dual-Format Mirror Parity (`HTML <-> Markdown`)**: Every HTML guide ships beside a
   1:1 mirror-parity Markdown file so headless, terminal, and Git-diff workflows inspect the exact
   same factual content.

## Complete 7 Families x 26 Categories Table

| Family | Category ID | Standalone HTML Form | Mirror-Parity Markdown Form |
| :--- | :--- | :--- | :--- |
| Quantitative Charts, Curves & Bridges | `bar_or_column_chart` | Native SVG <rect> bars with tabular-nums labels | Aligned numeric table with ratio column |
| Quantitative Charts, Curves & Bridges | `pie_or_donut_chart` | Native SVG stroke-dasharray rings with center KPI | Percentage share table summing to 100.0% |
| Quantitative Charts, Curves & Bridges | `radar_or_hex_chart` | Native SVG <polygon> concentric rings (>= #4A4A4A) | Multi-axis score matrix |
| Quantitative Charts, Curves & Bridges | `line_or_area_or_scatter_svg` | Native SVG <polyline>/<path> curves with crossings | Series sample table with crossover coordinates |
| Quantitative Charts, Curves & Bridges | `waterfall_or_bridge_chart` | Native SVG cumulative delta bars from gross to net | Stepwise Gross -> Delta -> Net table |
| Quantitative Charts, Curves & Bridges | `sankey_or_chord_or_treemap` | Native SVG proportional ribbons or nested blocks | Source -> Target -> Weight ledger table |
| Quantitative Charts, Curves & Bridges | `canvas_chart` | Deterministic <canvas> plot with tabular fallback | Keyframe / extrema summary table |
| Quantitative Charts, Curves & Bridges | `external_chart_lib` | Explicitly allowlisted library only when SVG is insufficient | Underlying numeric dataset table |
| Schedules, Gantt Lanes & Temporal Flows | `gantt_or_timeline` | Native SVG horizontal time lanes and milestone pills | Chronological wave/stage table with gates |
| Architecture, Logic/Data-Flow & 3D Geometry | `svg_diagram` | <svg class='diag' role='img' aria-label='...' viewBox='...'> | Structured node-edge adjacency list |
| Architecture, Logic/Data-Flow & 3D Geometry | `svg_data_exact` | svg.diag with data-exact-diagram='true' and unique data-diagram-id | Exact topology and boundary specification table |
| Architecture, Logic/Data-Flow & 3D Geometry | `flow_or_dag_or_state_chain` | Native SVG directed boxes + arrowheads or numbered rail | Ordered Stage -> Gate -> Refusal -> Output list |
| Architecture, Logic/Data-Flow & 3D Geometry | `architecture_or_topology` | Layered native SVG architecture or node-link graph | Component boundary & transport protocol matrix |
| Architecture, Logic/Data-Flow & 3D Geometry | `threejs_or_webgl_3d` | Interactive 3D scene with 2D summary fallback | Scene node / parameter table |
| Architecture, Logic/Data-Flow & 3D Geometry | `mermaid_block` | pre.mermaid with bundled runtime and explicit initialize() | Adjacency list (never raw unrendered text) |
| Comparison Matrices & Interactive Data Tables | `heatmap_or_matrix_table` | .tablewrap table with tabular-nums and semantic status pills | Exact GitHub-Flavored Markdown table |
| Comparison Matrices & Interactive Data Tables | `filter_or_sort_table` | Client-side select/search/checkbox filters + column sort | Complete default-sorted dataset table |
| Simulators, Bilingual Switching & Progressive Navigation | `interactive_simulator_or_calc` | Sliders and numeric inputs with parity-checked JS model | Sensitivity matrix + explicit formulas |
| Simulators, Bilingual Switching & Progressive Navigation | `bilingual_toggle` | Header button switching data-lang='en'|'ko' with aria-pressed | English primary sections with parallel Korean mirror blocks |
| Simulators, Bilingual Switching & Progressive Navigation | `tabs_navigation` | Sticky role='tablist' bar with keyboard & #hash navigation | H2 sections with table-of-contents anchors |
| Simulators, Bilingual Switching & Progressive Navigation | `details_disclosure` | Native <details>/<summary> for command receipts and proofs | Subsections or collapsible Markdown details blocks |
| Rehearsal, Audio, Math & Stepper Controls | `flashcard_or_quiz_or_rehearsal` | Reveal/hide Q&A cards with mastery counter | Structured Q&A checklist |
| Rehearsal, Audio, Math & Stepper Controls | `audio_narration_player` | Explicit opt-in only; verified relative audio files | Verbatim transcript block |
| Rehearsal, Audio, Math & Stepper Controls | `math_formula_or_eq` | Monospace dashed .eq box with units and definitions | Fenced formula block with variable legend |
| Rehearsal, Audio, Math & Stepper Controls | `checklist_or_stepper` | Ordered checklist with completion counter | Markdown task checklist (- [ ]) |
| Semantic Anchors, Callouts & Provenance Ledgers | `callout_or_badge` | Hue-coded bordered .card/.kpi/.callout/.badge elements | Blockquote alerts and KPI summary tables |
