# Patchwork-OS (preview)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

**Patchwork-OS** is a local Python workflow library and CLI. The `pwos` command initializes a workspace, launches an explicitly configured process, collects its transcript, and closes the run. An optional loopback web cockpit displays local runs. The package also contains workflow contracts and reference procedures.

## Quickstart: install and run a local process

> **`uv`-First Installation & Existing-Repo Integration**: See [INSTALL.md](INSTALL.md) for the recommended `uv venv` + `uv pip install` setup, headless vs interactive verification, and multi-family adapter routing, and [docs/architecture/assimilation-protocol.md](docs/architecture/assimilation-protocol.md) for the 7-stage non-destructive assimilation protocol.

Python 3.11 or newer and Git are required. After receiving repository access, clone and install into a virtual environment outside the checkout. The default installation uses the standard library. For the legacy Windows PTY only, install the `windows-terminal` extra. No vendor AI CLI or account is needed for this example.

Windows (PowerShell):

~~~powershell
git clone https://github.com/quamentalabs/patchwork-os.git
cd patchwork-os
python -m venv ../patchwork-venv
../patchwork-venv/Scripts/python.exe -m pip install .
../patchwork-venv/Scripts/python.exe examples/local_echo.py --workspace ../patchwork-demo
~~~

Linux / macOS:

~~~sh
git clone https://github.com/quamentalabs/patchwork-os.git
cd patchwork-os
python3 -m venv ../patchwork-venv
../patchwork-venv/bin/python -m pip install .
../patchwork-venv/bin/python examples/local_echo.py --workspace ../patchwork-demo
~~~

Use a new `patchwork-demo` directory for each run. The [example](examples/local_echo.py) refuses an existing workspace or one inside the checkout. It initializes the workspace, configures a plain Python echo process, and calls the installed `pwos` entry point through `init → doctor → run → status → collect → close`. It checks the exact echoed text, successful process exit, transcript hash, packaged procedure index, and released run lease. Success prints a JSON object with `"status": "passed"` and the run ID. Its `muse` configuration slot selects the local echo process; it does not launch a vendor agent.

The workspace retains the task, process configuration, transcript and run records under `.patchwork/`. Keep that directory private: its owner record contains a local API token. It is excluded by this repository's `.gitignore`. The optional [CI template](ci/quickstart.yml) defines this same installed-package example on Windows and Linux with Python 3.11. To enable GitHub Actions, copy it to `.github/workflows/quickstart.yml` using an account with workflow-management permission. The template is inactive in this repository; local results do not establish a GitHub Actions pass.

## Configure your own executable

`pwos --root /path/to/workspace init` creates `.patchwork/config.json` without overwriting existing configuration. Each `runtimes` entry uses an absolute `executable` path, an `args` array, `delivery` (`stdin` or `task_file`), and optional `model` and `effort`. Argument placeholders are `{model}`, `{effort}`, `{home}` and `{task_file}`. [examples/echo_backend.py](examples/echo_backend.py) is the executable payload used by the quickstart.

Using your environment's `pwos` executable:

~~~text
pwos --help
pwos --root /path/to/workspace doctor
pwos --root /path/to/workspace run muse --task-file /path/to/task.txt
pwos --root /path/to/workspace status RUN_ID
pwos --root /path/to/workspace collect RUN_ID
pwos --root /path/to/workspace close RUN_ID
pwos --root /path/to/workspace serve
~~~

`serve` starts the loopback-only web cockpit. Terminal mode uses a persistent PTY; `pwos input RUN_ID` reads input from stdin, and `collect` returns the transcript. The web display preserves terminal text and ANSI sequences without emulating a full terminal. The quickstart exercises task mode, not the browser or interactive terminal.

Vendor CLIs must be installed, authenticated and configured separately. The `cc`, `codex`, `agy` and `muse` labels do not establish successful native integration. A process exit or transcript does not prove native Edit, observed model/effort or independent review; the local echo run keeps native and review acceptance at `not_run`. [External native result attachment](docs/external-native.md) documents the optional, explicitly configured collector boundary. The package does not supply that external collector or establish its evidence by itself.

## Terminal messaging between live sessions

`patchwork_os.terminal_messaging` hands another live terminal session one pointer line and counts the message as delivered only when the recipient's own transcript records the exact acknowledgement. [docs/terminal-messaging.md](docs/terminal-messaging.md) describes the protocol, the backend matrix and the setup for a terminal that runs inside an editor.

~~~text
python examples/terminal_messaging_local.py --workspace ../patchwork-messaging-demo
~~~

The [example](examples/terminal_messaging_local.py) starts a plain local child process and exercises the `owned-pipe` backend only. Multiplexer, pseudo terminal, Windows console and editor routes are interfaces marked `not_run`; no vendor runtime or editor terminal is started or claimed.

## Python planning API

This separate example returns a nonexecuting plan dictionary:

```python
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from patchwork_os import plan_inter_cli_dispatch

with TemporaryDirectory() as directory:
    workspace = Path(directory)
    task = workspace / "task.md"
    task.write_bytes(b"Review a local nonsensitive sample.\n")
    plan = plan_inter_cli_dispatch(
        owner_session="local-evaluation",
        run_id="sample",
        target_runtime="codex",
        task_path=task,
        workspace_root=workspace,
        model_override="example-model",
    )
    assert plan["kind"] == "deploy2-cli-plan"
    assert plan["execution_supported"] is False
    assert plan["task"]["sha256"] == sha256(task.read_bytes()).hexdigest()
    assert plan["runtime_acceptance"] == "not_run"
    assert not Path(plan["run_dir"]).exists()
    assert not Path(plan["result_dir"]).exists()
    print(plan["kind"])
```

The API returns a plan dictionary. It does not launch an agent or create run/result directories. `launch_argv` is a descriptive compatibility template, not a supported command. `dry_run=False` raises `NotImplementedError`; a missing task raises `FileNotFoundError`, and a directory or other non-regular task raises `ValueError`. A real empty file is valid. `python -m patchwork_os.deploy_cli --help` is not a supported CLI; the observed baseline exited zero with no help output.

The quickstart covers the local process lifecycle, and the planning sample above covers only plan construction. Other APIs remain outside these examples: `bootstrap_agnostic_hub` writes project resources and can reach a Windows junction fallback; `safe_bind_spoke(..., allow_junction=True)` can invoke `cmd.exe /c mklink /J` when the directory symlink path fails on Windows; `build_deterministic_payload` can invoke `git diff` and `git status` when overrides are absent. `allow_junction=False` disables that junction branch, not every possible side effect, and does not bring these APIs into the evaluation scope. The existing default is unchanged. Runtime routing and setup/profile APIs also remain outside the sample and expose unverified example data, not assessed provider/compliance/model/cost guarantees.

Remove the package with the same environment's `python -m pip uninstall patchwork-os`. Delete only the dedicated environment and sample workspace you created when no longer needed. Uninstalling the package does not remove workspace data.

The repository's `.claude/settings.json` is intentionally empty. Existing statusline commands and permission allow entries are preserved in the inactive `.claude/settings.example.json`. Reading that example does not enable it. Any later manual configuration requires separate review of the commands, helpers, permissions, and local policy; it is not part of this evaluation. Do not overwrite user/global settings or enable external AI, hooks, or permission bypass for the sample.

ITAR status, company authorization, upstream license clearance, complete isolation and authenticated/signed dispatch are unverified. Task/prompt hashes are integrity descriptors, not signatures or authorization.

## Breaking Change Notice (Skill Rename)

- The core evidence-gate skeleton procedure was renamed to **`pwos-evidence-gates`** (short alias `evidence-gates`) with **zero public compatibility alias** (clean-room policy). Update any callers or configs referencing the previous name.

## Bounded ambition brief (optional, explicit invocation)

The [skill catalog](skills/INDEX.md) ships **40 core** skeleton procedures plus **17 optional** explicit-invocation procedures.

`pwos ambition` turns a task file you wrote into one reviewable JSON brief. It is opt-in: no other command invokes it, and it adds no hook, background process or permission. It reads only the files the task declares, prints one line of JSON to stdout and exits. It creates no workspace and does not construct or launch any runtime backend.

~~~text
pwos --root /path/to/evidence-root ambition --task task.json
python -m patchwork_os.ambition --root /path/to/evidence-root --task task.json
~~~

Both forms print byte-identical output. `--task` is a path inside the evidence root. For optional pinned-source observation, supply both `--upstream-skill` and `--upstream-license` as paths inside the root; they must match the recorded upstream bytes, and an absent pair reports `not_run`, which is not evidence that the upstream skill was adopted.

The task file has `schema_version` 1, `task_id`, `goal`, `scope.inputs` and `scope.outputs`, exactly three `alternatives` with distinct `altitude`, `depth` and `range` dimensions (each with `id`, `dimension`, `proposal`, `criterion`, `method` and `evidence` entries of `{path, sha256}`), and `sensor.verdict` (`clear`, `ambiguous` or `unknown`) with a `reason`. An optional `selection` is only a caller proposal. List every evidence path in `scope.inputs`; digests are lowercase hexadecimal without a prefix. Gather workflow and graph evidence first, run the brief, then ask an independent judge: see [`skills/pwos-ambition/SKILL.md`](skills/pwos-ambition/SKILL.md).

Exit 0 means a `draft` or `needs_review` brief, not that the task passed. Invalid schema, stale bytes, a path outside the root and a mismatched judge receipt or upstream pin exit 2 with a `{"status":"refused","reason":...}` line. An ambiguous or unknown sensor state, missing option evidence or a reported judge failure withdraws the proposed selection and escalates to the main model.

Honest limits:

- It does not generate proposals; the caller supplies all three alternatives.
- It does not authenticate the judge: a hash-matched receipt is reported as `reported_pass` or `reported_fail`, and different `reviewer` and `composer` strings do not prove different people or processes.
- It does not execute a local model; the sensor verdict is caller supplied.
- It does not enforce runtime permissions. Containment checks declared file references; it is not a sandbox, an access log or a filesystem snapshot, and a hash match attests bytes at read time only.
- It does not run the task. Roundtrip, runtime acceptance and learning acceptance stay `not_run` until separately observed.

Attribution: the altitude, depth and range framing follows [RoboNuggets/be-ambitious](https://github.com/robonuggets/be-ambitious) at commit `dc116a3ebd8cf772e4d0930626f67369bd60399d`; the upstream framework credits Felix Rieseberg. The upstream skill and its license are separate and unchanged, and this repository reproduces neither. See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

## 1. Repository Document Topology

```mermaid
flowchart TD
  H["Hub (knowledge/index.md)"] --> R["Raw (raw/source-manifest.md)"]
  H --> W["Wiki (wiki/patchwork-os-architecture.md)"]
  H --> L["Rules (rules/patchwork-os-contract.md)"]
  R --> G["AST Graph Design References"]
  W --> P["Prompt-Flow Design References"]
  L --> T["Escalation Contract References"]
```

## 2. Five Pillars and Design References

This table preserves design references and intended counterpart coverage. Upstream license/version provenance has not been independently verified here. Background hooks, live dispatch, model routing and graph services are not installed or proven by this table.

| Pillar | Design References | License Review | Intended Assimilation | Intended Counterpart Coverage |
| :--- | :--- | :--- | :--- | :--- |
| **1. Workflow Engine** | `morluto/rea`, `trailhq/Trail-Code` | Unverified | Event ledgers and workflow hooks | Bounded retries and dependency gates |
| **2. Meta-Prompting** | `NousResearch/hermes-agent`, `buildermethods/agent-os`, `mattpocock/skills` | Unverified | Skill/spec procedures | Explicit knowledge and mutation contracts |
| **3. Graph-Prompting** | `graft`, `johnfkoo951/cmds-llm-wiki`, `johnfkoo951/cmds-share` | Unverified | AST graph and three-layer wiki references | Pointer routing and local validation |
| **4. Prompt-Flow** | `nateherkai/AIS-OS` | Unverified | Role-separated pipeline procedures | Explicit capability and routing boundaries |
| **5. Lazy Hydration** | `Leonxlnx/unlazy` | Unverified | On-demand source reading | Index-first bounded context |

## 3. Repository Layout

- [`LICENSE`](LICENSE) — **Apache License 2.0** (`SPDX-License-Identifier: Apache-2.0`)
- [`NOTICE`](NOTICE) — Apache-2.0 attribution notice
- [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) — Design references, their observed licenses, and the included MIT helper code
- [`pyproject.toml`](pyproject.toml) — Package version, Python requirement and license-file reference
- `docs/architecture/patchwork-os-blueprint.md` — Full architectural blueprint
- [`docs/terminal-messaging.md`](docs/terminal-messaging.md) — Cross-terminal messaging protocol and its measured limits
- `knowledge/` — CMDS 3-layer knowledge hub (`index.md`, `raw/`, `wiki/`, `rules/`)
- `src/patchwork_os/` — Python configuration, binding, contract and dispatch-planning APIs; external runtime effects need separate evidence
- `.claude/` — Empty local-evaluation defaults, inactive opt-in settings example, and preserved optional helpers (`statusline.js`, `patchwork-statusline-hybrid.cjs`, `graft-statusline.cjs`)
- `tests/` — Unit and contract tests; passing tests do not establish live runtime acceptance

## 4. License

The project is licensed under the Apache License 2.0 ([`LICENSE`](LICENSE)), with attribution in [`NOTICE`](NOTICE). Commits made before this change carry the MIT License. The helpers in `.claude/helpers/` stay under the MIT License. [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) lists the design references and the included third-party code. This declaration does not establish upstream provenance, company approval or export-control clearance.

## Skeleton Subsystems (`config-json < input-json < --set`)

Fifteen pure-stdlib subsystems share one configuration contract
(`patchwork_os.config_loader.resolve_locked_config`): an example config under
`config/`, an optional input-json overlay, and repeatable `--set dotted.key=value`
overrides. Every one of them requires `--config-json`, refuses an unknown top-level
`--set` key with `UNKNOWN_SCHEMA_KEY`, and `security_locked_keys` refuse every overlay;
side effects default to dry-run, and exit codes are 0 (ok), 1 (findings or drift) and
2 (refused). The rows below are the `DELEGATED_COMMANDS` registry in
`src/patchwork_os/cli.py`, in registry order; each subsystem is reachable as
`pwos <name> ...` and has the dedicated test module named in its row
(`tests/test_readme_registry.py` keeps this table, the registry and the test files in step).

| Command | Module | Config | Test module | What it does |
|---|---|---|---|---|
| `pwos cockpit-v2` | `cockpit_v2_runtime.py` + `assets/cockpit_v2.html` | `config/cockpit_v2.example.json` | `tests/test_cockpit_v2_runtime.py` | Loopback-only HTTP/SSE control plane: pull-only hash-chained mailbox, live-pane worktree ownership guard, 5-axis ROI radar decision surface, surface registry, cross-OS keybinding contract, hybrid DOM + visual verification |
| `pwos decision-cmd` | `decision_cmd_engine.py` + `assets/decision_cmd.html` | `config/decision_cmd.example.json` | `tests/test_decision_cmd_engine.py` | Domain-agnostic N-source consensus, 5-strategy radar selector checked on final post-adjustment amounts, session-bound pulse regime ratchet and append-only `decisions.jsonl` with `authority: plan_only` |
| `pwos tranche-binpack` | `tranche_binpack.py` | `config/decision_cmd.example.json` | `tests/test_tranche_binpack.py` | Risk-capped capacity pool and paired N-tranche reduce-then-allocate planner with one final-amount verifier |
| `pwos calibrator` | `self_evolution_calibrator.py` | `config/decision_cmd.example.json` | `tests/test_self_evolution_calibrator.py` | Bounded closed-loop parameter calibration that emits proposals only |
| `pwos machine-sync` | `machine_sync.py` | `config/machine_sync.example.json` | `tests/test_machine_sync.py` | OS and machine agnostic 5-runtime parity of host rules, statusline/HUD, hooks, skills and MCP |
| `pwos code-graph` | `code_graph.py` | `config/code_graph.example.json` | `tests/test_code_graph.py` | SQLite WAL + FTS5 symbol and plain-Markdown link graph |
| `pwos self-evolution` | `self_evolution_loop.py` | `config/self_evolution_loop.example.json` | `tests/test_self_evolution_loop.py` | RuntimeAcceptance / LearningAcceptance / FRR evidence verifier with bound receipts |
| `pwos zero-hardcoding-lint` | `zero_hardcoding_lint.py` | `config/zero_hardcoding_lint.example.json` | `tests/test_zero_hardcoding_lint.py` | Anti-hardcoding, single-resolver and runtime-prefixed hook sprawl lint with scope completeness |
| `pwos resource-mirror` | `resource_mirror.py` | `config/resource_mirror.example.json` | `tests/test_resource_mirror.py` | Byte-parity check and sync of the packaged `resources/` mirror with required-scope checks |
| `pwos cmd` | `pwos_cmd.py` | `config/pwos_cmd.example.json` | `tests/test_pwos_cmd_server.py` | Loopback knowledge map, live object lineage and read-only echo panes |
| `pwos isolated-seat` | `isolated_seat.py` | `config/isolated_seat.example.json` | `tests/test_isolated_seat.py` | Single- and multi-machine WSL zero-context sealed-kit seat deploy planner, sanitized env, preimage edit verifier, and orphan-zero closeout |
| `pwos learn` | `learn_engine.py` | `config/learn_engine.example.json` | `tests/test_learn_engine.py` | All-aspect-agnostic cross-runtime mirror-parity learning classifier, byte-budget gate, and approval-receipt verifier |
| `pwos pattern-extract` | `pattern_extract.py` | `config/pattern_extract.example.json` | `tests/test_pattern_extract.py` | All-aspect-agnostic 5-runtime compact-epoch continuity, canonical CLI anti-reinvention guard, and DB-incremental frozen-centroid pattern & multi-map overlay extractor |
| `pwos template-gen` | `template_generator.py` | `config/template_generator.example.json` | `tests/test_template_generator.py` | Clean-room interactive HTML5 drag-and-drop modular Cockpit layout studio with ROI selector expand/collapse, memory/alerts dock, node-click detail popup, embedded vanilla-UI PTY/WSL terminal + 5-runtime×model×effort launch/reap console, SVG previews, and canonical JSON export ([canonical 5-zone `pwos-cmd` reference](examples/pwos_cmd/canonical_5zone_cockpit_reference.html), [embedded-terminal-and-launch-reap.md](docs/architecture/embedded-terminal-and-launch-reap.md)) |
| `pwos artifact-studio` | `artifact_studio.py` | `config/artifact_studio.example.json` | `tests/test_artifact_engine_classflow.py` | Plug-and-play `LoggableBase`/`FlowComponentBase` interactive 8-tab HTML/SVG studio renderer with per-tag XSS/SVG contrast sanitizer, canary-blind clean-room leak scanner, seeded synthetic showcase, and 1:1 mirror-parity Markdown companion ([synthetic 8-tab studio](examples/pwos_artifact/synthetic_8tab_decision_studio.html)) |

### Local command console

From the checkout, try a disposable end-to-end run with
`pwos cmd --config-json config/pwos_cmd.example.json smoke`.
Follow the [bring-up guide](docs/bringup/pwos-cmd-bringup.md) to run the
browser console. The [class flow guide](docs/architecture/python-class-flow-engine.md)
and [four examples](examples/class_flow/) show how to build another service
with the same components. The optional [console](skills/pwos-cmd/SKILL.md)
and [engine](skills/pwos-class-flow/SKILL.md) procedures describe both workflows.

The shared append-only ledger lives in `hash_chain_ledger.py`. The method card that
ties these together is [docs/architecture/frontier-methods-m1-m11.md](docs/architecture/frontier-methods-m1-m11.md),
and [templates/INTENT.example.md](templates/INTENT.example.md) keeps an originator's
verbatim intent separate from AI notes. Passing unit tests do not establish live
runtime acceptance on any particular host.

## Generalized Skill Skeleton Procedures (`skills/pwos-*`)

The [index](skills/INDEX.md) lists all 54 procedures under the `pwos-*`
namespace. Use `patchwork_os.skills_registry.resolve_skill_id` to resolve
short aliases. The quickstart reads the packaged index under
`patchwork_os/resources/skills/`. These runbooks require explicit setup
for vendor integration. Verify any referenced hooks and launchers separately.

- [`skills/pwos-terminal-messaging/SKILL.md`](skills/pwos-terminal-messaging/SKILL.md) - Route by observed terminal backend, type a pointer line once, accept only the recipient's own acknowledgement
- [`skills/pwos-grilling/SKILL.md`](skills/pwos-grilling/SKILL.md) - Relentless one-question-at-a-time decision-tree interview
- [`skills/pwos-quarry/SKILL.md`](skills/pwos-quarry/SKILL.md) - Durable write-before-next-question requirement extraction
- [`skills/pwos-deconstruct/SKILL.md`](skills/pwos-deconstruct/SKILL.md) - 7-stage `KK/KU/UK/UU` + `FRR` epistemic deconstruction and option scoring
- [`skills/pwos-crucible/SKILL.md`](skills/pwos-crucible/SKILL.md) - Multi-round construction-blind design smelting with seeded-flaw dryness assay
- [`skills/pwos-systematic-debugging/SKILL.md`](skills/pwos-systematic-debugging/SKILL.md) - 7-phase ledger-first read-only root-cause analysis and mutation debugging
- [`skills/pwos-tdd/SKILL.md`](skills/pwos-tdd/SKILL.md) - 9-step hand-compose, register-early, scriptify, and run-x3 byte-parity build order
- [`skills/pwos-stdd/SKILL.md`](skills/pwos-stdd/SKILL.md) - 3-tier role-disjoint subagent-driven development + TDD lifecycle
- [`skills/pwos-evidence-gates/SKILL.md`](skills/pwos-evidence-gates/SKILL.md) - 6-gate `3xPR + FRR + KK/KU/UK/UU + no-tradeoff` execution wrapper
- [`skills/pwos-wfc/SKILL.md`](skills/pwos-wfc/SKILL.md) - 5-wave `MPT:N` Multi-Persona Triage DAG orchestration
- [`skills/pwos-rea/SKILL.md`](skills/pwos-rea/SKILL.md) - 4-stage Forward-Reverse-Roundtrip (`FRR`) reverse-engineering verification


## Portable Knowledge and Agent Procedures

The [portable infrastructure architecture](docs/architecture/portable-agent-infrastructure.md)
and its [skill catalog](skills/INDEX.md) describe a generic LLM-wiki with
separate raw sources, curated knowledge, and rules. Deterministic navigation,
scoped turn-start retrieval, bounded automatic memory injection, and next-use
learning checks are specified as procedures and schema sketches for independent
implementation. No external wiki application or MCP server is required by this
profile; existing optional integration skills remain available.

The [memory hub](skills/pwos-memory-hub/SKILL.md),
[experience loop](skills/pwos-experience-loop/SKILL.md), and
[role catalog](skills/pwos-role-catalog/SKILL.md) link evidence, decisions,
procedures and reusable roles through a common hub and task-specific spokes.
The new procedures also cover code graphs, artifact inspection, delivery,
branch convergence, browser observation, local sensors, and development phases.
These documents do not install a memory service or prove native runtime support.

The three-layer knowledge model takes conceptual inspiration from
[cmds-llm-wiki](https://github.com/johnfkoo951/cmds-llm-wiki); its code,
configuration and wiki content are not included here. See
[design references and their observed license status](THIRD_PARTY_NOTICES.md).

## Universal Install & Architecture Dual-Format Guide (ENG / KOR)

- Standalone interactive HTML (English default + instant `<ENG / KOR>` toggle, 6 native exact SVGs): [`docs/guides/patchwork-os-install-and-architecture-guide.html`](docs/guides/patchwork-os-install-and-architecture-guide.html)
- 1:1 Mirror-Parity Markdown: [`docs/guides/patchwork-os-install-and-architecture-guide.md`](docs/guides/patchwork-os-install-and-architecture-guide.md)
- Single- & Multi-Machine WSL Isolated Seat Deploy: [`docs/architecture/isolated-seat-wsl-deploy.md`](docs/architecture/isolated-seat-wsl-deploy.md)
- 26-Category Visualization Taxonomy: [`docs/architecture/artifact-viz-taxonomy.md`](docs/architecture/artifact-viz-taxonomy.md)
- Staged Adoption Matrix for Established Systems (Brownfield B1-B12): [`docs/architecture/established-host-migration-matrix.md`](docs/architecture/established-host-migration-matrix.md)
