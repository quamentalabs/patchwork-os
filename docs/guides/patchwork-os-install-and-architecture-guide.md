# Patchwork-OS Universal Install & Architecture Guide (Mirror-Parity Markdown)

> **Dual-Format Mirror Parity**: This Markdown document mirrors the standalone interactive HTML artifact `docs/guides/patchwork-os-install-and-architecture-guide.html` (which defaults to **English (`en`)** with an instant `<ENG / KOR>` toggle button). Both formats carry identical OS installation commands, 13 CLI subsystems (including 5-runtime continuity, CLI anti-reinvention guard, and incremental multi-map pattern extraction), 7-stage assimilation stages, WSL isolated-seat rules, quantitative tables, and the 26-category visualization taxonomy.

> **이중 형식 미러 패리티 (한국어 요약)**: 이 문서는 영어 기본값과 `<ENG / KOR>` 즉시 전환 버튼을 제공하는 standalone HTML 아티팩트(`docs/guides/patchwork-os-install-and-architecture-guide.html`)의 1:1 미러 패리티 Markdown 버전입니다.

## 1. Overview, Wave Gantt & 6-Axis Architecture Profile (개요 · 웨이브 간트 · 6축 프로파일)

### Wave Progression Table (HTML Gantt Mirror)

| Wave | Scope | Primary Gate | Status |
| :--- | :--- | :--- | :--- |
| W1 | 10 Pure-Stdlib Subsystems + Class-Flow Skeleton | 3-Layer Config + Mirror Check | Complete |
| W2 | `uv`-First Cold Install + 7-Stage Non-Destructive Assimilation | Clean Venv + Stress Suite | Complete |
| W3 | `pwos isolated-seat` (Single/Multi-Machine WSL) + `pwos learn` | Isolation + Approval Negative Controls | Complete |
| W4 | 26-Category Viz Taxonomy + Bilingual (`ENG`/`KOR`) Dual Guide | HTML <-> MD Parity + Clean-Room Scan | Complete |
| W5 | `pwos pattern-extract`: 5-Runtime Continuity + CLI Guard + Frozen-Centroid Multi-Map Extractor | Continuity + Guard + Incremental DB Tests | Complete |

### Subsystem Composition (HTML Donut Mirror — 100.0%)

| Role Group | Count | Share | Modules |
| :--- | ---: | ---: | :--- |
| Governance & Parity | 4 | 30.8% | `zero-hardcoding-lint`, `resource-mirror`, `machine-sync`, `learn` |
| Runtime & Dispatch | 3 | 23.1% | `cockpit-v2`, `cmd`, `isolated-seat` |
| Decision & Evolution | 3 | 23.1% | `decision-cmd`, `tranche-binpack`, `calibrator` |
| Graph & Patterns | 3 | 23.1% | `code-graph`, `self-evolution`, `pattern-extract` |

### 6-Axis Quality Profile (HTML Radar Mirror)

| Axis | Baseline | Upgraded | Key Upgrade |
| :--- | ---: | ---: | :--- |
| Portability | 72 | 96 | Windows / WSL2 / macOS / Linux `uv`-first zero-dep install |
| Seat Isolation | 68 | 97 | `0700` sealed-kit, `env -u`, DrvFS refusal, residue probe |
| Determinism | 76 | 98 | 12/12 3-layer locked-config CLIs + SHA-256 receipts |
| Multi-Family Routing | 70 | 96 | Decoupled `(adapter_id, model_family, model_id)` routing |
| Parity | 74 | 97 | `pwos learn` 18KB/16KB caps + resource-mirror + HTML<->MD |
| Visual/MD Fidelity | 66 | 95 | 7 families x 26 categories + default-ENG `<ENG/KOR>` guide |

## 2. OS-Agnostic Installation: Windows, WSL2, macOS, Linux (OS별 범용 설치)

### Step 0: Acquire Repository & Invoke Pattern (저장소 취득 및 실행 경로)

```bash
git clone <repository-url> patchwork-os
cd patchwork-os
```

- Install non-editably into an external isolated `uv` venv (`uv venv ~/venvs/pwos --python 3.12` then `uv pip install --python ~/venvs/pwos/bin/python ".[dev]"`; Windows: `$env:USERPROFILE\venvs\pwos\Scripts\python.exe`), then run smoke verification against a fresh nonexistent directory (`~/venvs/pwos/bin/python -B examples/local_echo.py --workspace /tmp/pwos-smoke-new`; Windows: `--workspace $env:TEMP\pwos-smoke-new`). Use `-e ".[dev]"` in a repo-local `.venv` only for active source editing.
- *(한국어)* 비파괴 표준 설치는 저장소 외부 `uv` venv(`~/venvs/pwos`)에 non-editable 설치 후 존재하지 않는 새 디렉터리로 `examples/local_echo.py --workspace /tmp/pwos-smoke-new`(Windows `$env:TEMP\pwos-smoke-new`)를 검증합니다(소스 개발 시에만 저장소 내부 `.venv` editable `-e` 사용).

| OS / Surface | `uv`-First Isolated Venv Install | Direct Zero-Install Check | Key OS Guardrail |
| :--- | :--- | :--- | :--- |
| **Windows (PowerShell)** | `uv venv $env:USERPROFILE\venvs\pwos --python 3.12` then `uv pip install --python $env:USERPROFILE\venvs\pwos\Scripts\python.exe ".[dev]"` | `$env:PYTHONPATH="src"; python -X utf8 -B -m patchwork_os doctor` | Always pass `CREATE_NO_WINDOW` and `shell=False`; avoid PS 5.1 `&&` chaining. |
| **WSL2 (Ubuntu/Debian)** | `uv venv ~/venvs/pwos --python 3.12 && uv pip install --python ~/venvs/pwos/bin/python ".[dev]"` | `PYTHONPATH=src python3 -X utf8 -B -m patchwork_os doctor` | Keep active checkouts, `~/venvs/pwos`, & isolated kits on native Linux ext4/tmp (e.g. `~/work/patchwork-os`), never `/mnt/<drive>` DrvFS. |
| **macOS** | `uv venv ~/venvs/pwos --python 3.12 && uv pip install --python ~/venvs/pwos/bin/python ".[dev]"` | `PYTHONPATH=src python3 -X utf8 -B -m patchwork_os doctor` | Never mutate system macOS Python; use isolated `uv` venv. |
| **Linux (Native/SSH)** | `uv venv ~/venvs/pwos --python 3.12 && uv pip install --python ~/venvs/pwos/bin/python ".[dev]"` | `PYTHONPATH=src python3 -X utf8 -B -m patchwork_os doctor` | Works on pip-less `uv` venvs and headless SSH (`LC_ALL=C.UTF-8`). |

- Built-in top-level `pwos doctor` probes every configured runtime adapter binary; `pwos wait-decision --config-json config/domain_cmd_store.example.json --store-root <dir> --after-seq auto --timeout 300` waits on verified decision ledgers.

## 3. 3-Layer Config & 7-Stage Non-Destructive Assimilation (3계층 설정 및 7단계 흡수)

- **Precedence**: `config-json` (Layer 1 baseline + `security_locked_keys`) < `input-json` (Layer 2 overlay) < `--set key=value` (Layer 3 targeted override) -> Fail-Closed Lock Gate (`LOCKED_KEY_OVERRIDE_REFUSED`, `UNKNOWN_SCHEMA_KEY`, SHA-256 provenance).
- **Stages**: `S1 Snapshot & Inventory` -> `S2 Capability Gap Map` -> `S3 Boundary Lock` -> `S4 Isolated Staging` -> `S5 Cross-Family Verification` -> `S6 Rollback-Safe Merge (CAS)` -> `S7 Closed-Loop Audit`.
- *(한국어)* 모든 서브시스템은 `config-json < input-json < --set` 3계층 우선순위와 `security_locked_keys` 잠금을 공유하며, 기존 저장소를 파괴하지 않는 7단계 비파괴 흡수 절차(`S1~S7`)로 점진 통합합니다.

## 4. Staged Adoption on Established Systems: Brownfield Matrix B1-B12 (기존 구축 시스템 단계적 도입)

- **4-Phase Protocol**: `Phase 0 Read-Only Probe` (preimage capture, zero writes) -> `Phase 1 Sidecar Coexistence` (external `uv` venv, zero host `pyproject.toml` mutation) -> `Phase 2 Selective Adoption` (`--input-json` team overlay, 18 KB / vanish / lock gates) -> `Phase 3 Cross-Family CAS & Verified Rollback` (`composer != validator`, `--force-with-lease`, backup ref restore).
- *(한국어)* 기존 시스템의 성숙도를 특정하지 않고 12개 현실 아키타입(`B1`~`B12`)을 4단계 비파괴 프로토콜과 자동 스트레스 테스트(`tests/test_established_host_assimilation_matrix.py`)로 검증했습니다. 상세 규격: `docs/architecture/established-host-migration-matrix.md`.

| ID | Existing System Archetype (ENG) | 기존 시스템 아키타입 (KOR) | Non-Destructive Safeguard | Verified Gate / Refusal |
| :--- | :--- | :--- | :--- | :--- |
| **B1** | Minimal Git Repo (AGENTS.md + custom scripts/) | 초기 Git 레포 (AGENTS.md + 커스텀 scripts/) | pwos init writes strictly under .patchwork/; 0 existing bytes changed | `preimage SHA-256 unchanged` |
| **B2** | Hook-Heavy Agent Runtime Repo (.runtime/hooks + custom skills + >18KB rules.md) | Claude 중심 레포 (기존 훅·커스텀 스킬·18KB 초과 CLAUDE.md) | Preserves existing hook settings & custom skills; pwos learn enforces 18KB cap | `PROJECTION_OVER_BUDGET` |
| **B3** | 2-Binary Multi-Family CLI Host (adapter-a + multi-family adapter-b + steering/) | 2-바이너리 멀티패밀리 호스트 (cc + kiro + steering/) | Routes by (adapter, family, model) -> full_cross_family; pins live catalog | `MODEL_EXPLICIT_REQUIRED` |
| **B4** | Legacy Multi-Runtime Drift Repo (runtime_a_*.py, runtime_b_*.py, non-portable FM) | 멀티-런타임 드리프트 레포 (런타임 접두어 훅·비이식 프런트매터) | zero-hardcoding-lint catches duplicate stems; pwos learn blocks vanish FM | `HS001_RUNTIME_PREFIXED_DUPLICATE / FRONTMATTER_VANISH_HAZARD` |
| **B5** | Existing Python Monorepo (pyproject.toml, uv.lock, .venv/, host pytest) | 기존 Python 모노레포 (pyproject.toml·uv.lock·기존 pytest) | External uv sidecar venv (dependencies=[]) coexists with zero host edits | `host pytest + pwos rc=0` |
| **B6** | Proxy-Polluted Enterprise Host (HTTP/HTTPS/ALL_PROXY + pip-less uv) | 프록시 오염·pip-less 기업 호스트 (HTTP/ALL_PROXY + PARENT_SESSION_ID) | Non-editable uv venv passes local_echo.py; seats strip full env_strip_vars | `env_strip_vars + local_echo rc=0` |
| **B7** | Dirty Git Worktree + Uncommitted WIP + Untracked .env Secrets | 미커밋 WIP + 미추적 .env 비밀파일 존재 작업트리 | Preimage snapshot guards WIP; seal-kit refuses .env/.git/keys fail-closed | `KIT_FORBIDDEN_MARKER / PARENT_TREE_CONTAMINATED` |
| **B8** | Older Patchwork-OS In-Place Upgrade (Custom --input-json Overlays) | 구버전 Patchwork-OS 인플레이스 업그레이드 (팀 오버라이드 보유) | 3-layer config preserves valid team overlays; rejects locked-key mutation | `LOCKED_KEY_OVERRIDE_REFUSED` |
| **B9** | Occupied Ports (8765+) + Live Operator/Service Tmux Sessions | 포트 점유 상태 + 운영 중 서비스/운영자 tmux 세션 공존 | --set port=<free> avoids collision; protected_tmux_globs protects live sessions | `ORPHAN_SESSION_REMAINING (seat-* only)` |
| **B10** | Existing Knowledge Vault / Curated MEMORY.md Index | 기존 지식 볼트 / MEMORY.md 인덱스 보유 환경 | pwos learn defaults mutations_performed=false and blocks direct MEMORY.md edits | `INDEX_DIRECT_EDIT_FORBIDDEN` |
| **B11** | Windows + WSL2 Dual-Surface Hybrid (DrvFS /mnt/c + CRLF + PE/ELF) | Windows + WSL2 혼합 호스트 (DrvFS /mnt/c + CRLF + PE/ELF) | Refuses DrvFS; strips CRLF; Mode-A runner bundles inputs & extracts JSON result | `DRVFS_ACTIVE_KIT_FORBIDDEN / LF-only` |
| **B12** | High-Assurance Repo + Fault Injection & CAS Race Rollback | 고보증 팀 저장소 + 결함 주입 및 CAS 경합 롤백 훈련 | verify_approval blocks tampered digests; --force-with-lease aborts cleanly | `PROPOSAL_DIGEST_TAMPERED / CAS abort` |

## 5. Single- & Multi-Machine WSL Zero-Context Isolated Seat Deploy (WSL 격리 시트 배포)

- **CLI Verbs**: `pwos isolated-seat` provides `contract`, `route-inventory`, `seal-kit`, `plan-launch --kit-mode <readonly_audit|scoped_write> --emit-runner-script`, `verify-result`, and `render-residue-probe`. All POSIX commands run inside WSL2/Linux using `~/venvs/pwos/bin/pwos` (from Windows PowerShell, delegate via `wsl.exe -- bash -lc ...`).
- **Single-Machine (`single_machine_wsl`)**: Windows host -> `wsl.exe -e tmux new-session -d -s seat-<wave>--<seat>` -> native Linux `/tmp/pwos-seats/<wave>/<seat>` (`0700`).
- **Multi-Machine (`multi_machine_ssh_wsl`)**: Host A -> `ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -p <port>` (requires `known_hosts` pre-registration and LF-only base64 stdin) -> remote Linux/WSL `/tmp/pwos-seats/<wave>/<seat>` (`0700`).
- **Core Refusal Codes**: `DRVFS_ACTIVE_KIT_FORBIDDEN`, `KIT_SYMLINK_FORBIDDEN`, `KIT_FORBIDDEN_MARKER`, `BYPASS_ON_READONLY_REFUSED`, `ANSWER_UNEDITED_PREIMAGE`, `PARENT_TREE_CONTAMINATED`, `KIT_INPUT_MUTATED`, `RESULT_LEASE_REFUSED`, `MODEL_EXPLICIT_REQUIRED`, `MODEL_NOT_IN_LIVE_CATALOG`, `ORPHAN_SESSION_REMAINING`.
- *(한국어)* 단일 머신(로컬 WSL2)과 다중 머신(SSH->원격 WSL/Linux) 모두 네이티브 ext4/tmp `0700` 봉인 킷, 환경변수 정화(`env -u`), `cc`+멀티패밀리 `kiro` 역량 분리 라우팅, 사전 해시 편집 증명 및 고아 세션 0건(`orphan_count == 0`)을 강제합니다.
- Full procedure, rules (`R1..R10`), and 4 patterns + 14 antipatterns: `docs/architecture/isolated-seat-wsl-deploy.md`.

## 6. Thirteen Pure-Stdlib CLI Subsystems (13개 순수 표준라이브러리 CLI 서브시스템)

| Command | Module | Config | Purpose (ENG) | 역할 (KOR) |
| :--- | :--- | :--- | :--- | :--- |
| `pwos cockpit-v2` | `cockpit_v2_runtime.py` | `config/cockpit_v2.example.json` | Dry-run plan and contract for loopback control-plane orchestration. | 루프백 컨트롤 플레인 오케스트레이션 드라이런 계획 및 계약. |
| `pwos decision-cmd` | `decision_cmd_engine.py` | `config/decision_cmd.example.json` | Plan-only multi-axis strategy scoring and selector payload engine. | 플랜 전용 다축 전략 채점 및 선택기 페이로드 엔진. |
| `pwos tranche-binpack` | `tranche_binpack.py` | `config/decision_cmd.example.json` | Exact penny-preserving integer-cent tranche allocation planner. | 1센트 오차 없는 정수 센트 분할 트랜치 배분 플래너. |
| `pwos calibrator` | `self_evolution_calibrator.py` | `config/decision_cmd.example.json` | Bounded parameter calibration with clamping and rollback receipts. | 상하한 클램핑 및 롤백 영수증 기반 파라미터 자가 보정기. |
| `pwos machine-sync` | `machine_sync.py` | `config/machine_sync.example.json` | Multi-host canonical mirror-parity planner and drift classifier. | 멀티호스트 카노니컬 미러 패리티 계획 및 드리프트 분류기. |
| `pwos code-graph` | `code_graph.py` | `config/code_graph.example.json` | SQLite AST symbol and edge indexer for deterministic code context. | 결정론적 코드 컨텍스트용 SQLite AST 심볼·엣지 인덱서. |
| `pwos self-evolution` | `self_evolution_loop.py` | `config/self_evolution_loop.example.json` | Append-only closed-loop feedback and graduation ledger. | 추가 전용 폐루프 피드백 및 승격 원장. |
| `pwos zero-hardcoding-lint` | `zero_hardcoding_lint.py` | `config/zero_hardcoding_lint.example.json` | Static lint forbidding hardcoded paths, hosts, and runtime-prefixed sprawl. | 하드코딩 경로·호스트·런타임 접두어 스크립트 난립 방지 정적 린터. |
| `pwos resource-mirror` | `resource_mirror.py` | `config/resource_mirror.example.json` | Verifies and syncs root docs/skills into packaged Python resources. | 루트 문서·스킬을 패키지 리소스로 바이트 단위 동기화·검증. |
| `pwos cmd` | `pwos_cmd.py` | `config/pwos_cmd.example.json` | Local knowledge-map, xterm bridge, and doctor console skeleton. | 로컬 지식맵·xterm 브리지·doctor 콘솔 스켈레톤. |
| `pwos isolated-seat` | `isolated_seat.py` | `config/isolated_seat.example.json` | Single- and multi-machine WSL zero-context sealed-kit seat planner and verifier. | 단일/다중 머신 WSL 무맥락 봉인 킷 시트 배포 계획·검증기. |
| `pwos learn` | `learn_engine.py` | `config/learn_engine.example.json` | Cross-runtime mirror-parity learning classifier, budget checker, and approval gate. | 크로스-런타임 미러 패리티 학습 분류·예산 검증·승인 게이트. |
| `pwos pattern-extract` | `pattern_extract.py` | `config/pattern_extract.example.json` | 5-runtime compact-epoch continuity, CLI anti-reinvention guard, full-prompt skill-alias resolver (`resolve-aliases`), DB-incremental frozen-centroid multi-map extractor (`extract-repo-maps`), and 4-disposition synergy upgrade synthesizer (`synthesize-upgrades`). | 5-런타임 압축 연속성·CLI 재발명 가드·전체 프롬프트 스킬 별칭 해석기(`resolve-aliases`)·증분 SQLite 동결 K-means 멀티맵 추출기(`extract-repo-maps`)·4-처분 시너지 업그레이드 합성기(`synthesize-upgrades`). |
| `pwos template-gen` | `template_generator.py` | `config/template_generator.example.json` | Interactive HTML5 drag-and-drop modular Cockpit layout studio with ROI selector expand/collapse, memory/alerts dock, node-click detail popup, SVG previews, and canonical layout JSON export. | ROI 선택기 접기/펼치기·메모리/알림 독·노드 클릭 상세 팝업·SVG 미리보기·정본 레이아웃 JSON 내보내기를 제공하는 HTML5 드래그-앤-드롭 모듈형 콕핏 스튜디오. |
| `pwos artifact-studio` | `artifact_studio.py` | `config/artifact_studio.example.json` | Plug-and-play LoggableBase/FlowComponentBase 8-tab interactive HTML/SVG studio with per-tag sanitizer, canary-blind clean-room leak scanner, and 1:1 Markdown companion. | LoggableBase/FlowComponentBase 기반 플러그-앤-플레이 8탭 인터랙티브 HTML/SVG 스튜디오(태그별 보안 새니타이저·카나리아 비노출 클린룸 스캐너·1:1 Markdown 동반 출력). |

## 7. Complete 7 Families x 26 Visualization Categories (26개 전체 시각화 카테고리)

| # | Family | Category ID | Standalone HTML Form | Mirror-Parity Markdown Form |
| ---: | :--- | :--- | :--- | :--- |
| 1 | Quantitative Charts, Curves & Bridges | `bar_or_column_chart` | Native SVG <rect> bars with tabular-nums labels | Aligned numeric table with ratio column |
| 2 | Quantitative Charts, Curves & Bridges | `pie_or_donut_chart` | Native SVG stroke-dasharray rings with center KPI | Percentage share table summing to 100.0% |
| 3 | Quantitative Charts, Curves & Bridges | `radar_or_hex_chart` | Native SVG <polygon> concentric rings (>= #4A4A4A) | Multi-axis score matrix |
| 4 | Quantitative Charts, Curves & Bridges | `line_or_area_or_scatter_svg` | Native SVG <polyline>/<path> curves with crossings | Series sample table with crossover coordinates |
| 5 | Quantitative Charts, Curves & Bridges | `waterfall_or_bridge_chart` | Native SVG cumulative delta bars from gross to net | Stepwise Gross -> Delta -> Net table |
| 6 | Quantitative Charts, Curves & Bridges | `sankey_or_chord_or_treemap` | Native SVG proportional ribbons or nested blocks | Source -> Target -> Weight ledger table |
| 7 | Quantitative Charts, Curves & Bridges | `canvas_chart` | Deterministic <canvas> plot with tabular fallback | Keyframe / extrema summary table |
| 8 | Quantitative Charts, Curves & Bridges | `external_chart_lib` | Explicitly allowlisted library only when SVG is insufficient | Underlying numeric dataset table |
| 9 | Schedules, Gantt Lanes & Temporal Flows | `gantt_or_timeline` | Native SVG horizontal time lanes and milestone pills | Chronological wave/stage table with gates |
| 10 | Architecture, Logic/Data-Flow & 3D Geometry | `svg_diagram` | <svg class='diag' role='img' aria-label='...' viewBox='...'> | Structured node-edge adjacency list |
| 11 | Architecture, Logic/Data-Flow & 3D Geometry | `svg_data_exact` | svg.diag with data-exact-diagram='true' and unique data-diagram-id | Exact topology and boundary specification table |
| 12 | Architecture, Logic/Data-Flow & 3D Geometry | `flow_or_dag_or_state_chain` | Native SVG directed boxes + arrowheads or numbered rail | Ordered Stage -> Gate -> Refusal -> Output list |
| 13 | Architecture, Logic/Data-Flow & 3D Geometry | `architecture_or_topology` | Layered native SVG architecture or node-link graph | Component boundary & transport protocol matrix |
| 14 | Architecture, Logic/Data-Flow & 3D Geometry | `threejs_or_webgl_3d` | Interactive 3D scene with 2D summary fallback | Scene node / parameter table |
| 15 | Architecture, Logic/Data-Flow & 3D Geometry | `mermaid_block` | pre.mermaid with bundled runtime and explicit initialize() | Adjacency list (never raw unrendered text) |
| 16 | Comparison Matrices & Interactive Data Tables | `heatmap_or_matrix_table` | .tablewrap table with tabular-nums and semantic status pills | Exact GitHub-Flavored Markdown table |
| 17 | Comparison Matrices & Interactive Data Tables | `filter_or_sort_table` | Client-side select/search/checkbox filters + column sort | Complete default-sorted dataset table |
| 18 | Simulators, Bilingual Switching & Progressive Navigation | `interactive_simulator_or_calc` | Sliders and numeric inputs with parity-checked JS model | Sensitivity matrix + explicit formulas |
| 19 | Simulators, Bilingual Switching & Progressive Navigation | `bilingual_toggle` | Header button switching data-lang='en'|'ko' with aria-pressed | English primary sections with parallel Korean mirror blocks |
| 20 | Simulators, Bilingual Switching & Progressive Navigation | `tabs_navigation` | Sticky role='tablist' bar with keyboard & #hash navigation | H2 sections with table-of-contents anchors |
| 21 | Simulators, Bilingual Switching & Progressive Navigation | `details_disclosure` | Native <details>/<summary> for command receipts and proofs | Subsections or collapsible Markdown details blocks |
| 22 | Rehearsal, Audio, Math & Stepper Controls | `flashcard_or_quiz_or_rehearsal` | Reveal/hide Q&A cards with mastery counter | Structured Q&A checklist |
| 23 | Rehearsal, Audio, Math & Stepper Controls | `audio_narration_player` | Explicit opt-in only; verified relative audio files | Verbatim transcript block |
| 24 | Rehearsal, Audio, Math & Stepper Controls | `math_formula_or_eq` | Monospace dashed .eq box with units and definitions | Fenced formula block with variable legend |
| 25 | Rehearsal, Audio, Math & Stepper Controls | `checklist_or_stepper` | Ordered checklist with completion counter | Markdown task checklist (- [ ]) |
| 26 | Semantic Anchors, Callouts & Provenance Ledgers | `callout_or_badge` | Hue-coded bordered .card/.kpi/.callout/.badge elements | Blockquote alerts and KPI summary tables |
