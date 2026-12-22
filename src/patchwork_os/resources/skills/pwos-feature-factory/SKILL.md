---
name: pwos-feature-factory
alias: feature-factory
description: Scaffold and grow any feature or skeleton CLI on the unified config-json, input-json and --set layer contract with locked keys, a RED baseline, determinism checks and a cross-family review gate.
category: skills-and-packages
tier: tier-2-methodology-shim
paradigms:
  - never-hardcode
  - config-json-input-json-set
  - red-green-refactor
---

# Patchwork-OS Feature Factory (pwos-feature-factory)

## Overview

This procedure builds a feature or a skeleton CLI the same way every time: one module with a `main(argv)` entry, one example config under `config/`, one SKILL.md and one test file. Configuration always flows through `patchwork_os.config_loader.resolve_locked_config` and `add_three_layer_cli_arguments`, so tunables live in JSON and never in code.

## Invariants

- Precedence is `config-json < input-json < --set key=value`; `security_locked_keys` can never be changed by an overlay (`LOCKED_KEY_OVERRIDE_REFUSED`), and `--set` may not invent unknown top-level keys (`UNKNOWN_SCHEMA_KEY`).
- Config files carry `schema_version`, `kind` and `security_locked_keys`; the loader pins `kind`.
- Every receipt carries the effective config digest from `_config_provenance`.
- Exit codes are 0 for success, 1 for findings or drift where applicable, and 2 for a refusal.
- Side effects default to dry-run; an explicit `--set execute=true` or equivalent is required to write.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Probe Existing Coverage, CLI Guard, and Level-Up Triage

Search the code graph (`pwos code-graph search`), resolve any skill aliases (`pwos pattern-extract resolve-aliases`), run `pwos pattern-extract check-cli-guard` against candidate script paths, and run `pwos learn level-up` (`eliminate`, `automate`, `delegate`, `defer`) before creating anything; upgrade an existing canonical CLI module when it already covers the need.

### Stage 2: Write the RED Baseline

Write the test first against the intended CLI and config contract, and observe it fail for the expected reason.

### Stage 3: Scaffold Module, Config and Skill

Create the module with the shared layer arguments, the example config with locked keys and neutral placeholder values, and the SKILL.md with Overview, Invariants, ordered Stages, Artifacts and Hard Boundaries.

### Stage 4: GREEN, Determinism, Lint, and Closed-Loop Pattern Feedforward

Make the test pass, run the CLI three times on the same input and compare output digests, run `pwos zero-hardcoding-lint` with the module listed in `cli_scope`, and run `pwos pattern-extract extract-repo-maps` + `pwos pattern-extract synthesize-upgrades` (`pwos learn propose` / `level-up` feedforward) to persist incremental multi-map drift signals and 4-disposition synergy upgrades without hardcoded thresholds.

### Stage 5: Register and Review

Register the skill in `skills/INDEX.md` and the registry, mirror packaged resources, and hand the exact revision to a reviewer from a different model family.

## Artifacts and Verification Gates

- RED and GREEN test output, three matching output digests, and a clean lint receipt.
- Registry and resource mirror parity checked by the skeleton test suite.

## Hard Boundaries

- Never hardcode a host, path, credential, endpoint, weight or threshold that belongs in config.
- Never add a write path without a dry-run default.
- Never self-approve; the review verdict comes from a different family.
