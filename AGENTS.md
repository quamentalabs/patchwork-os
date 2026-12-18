# Patchwork-OS Agent Rules (Neutral Hub SSoT)

This file is the canonical project-scope instruction hub for all supported CLI runtimes (Claude Code, Codex, Gemini/AGY, Muse, and Kiro-CLI). Runtime-specific entry files (`CLAUDE.md`, `GEMINI.md`) stay thin spokes pointing back to this file.

## Core Operating Principles

1. **Evidence before claims**: Never report an unexecuted check as passing. Report unrun checks honestly as `not_run` and bind every verified claim to an observed file, line, hash, or command output.
2. **Root-cause resolution**: Fix structural defects at their single source of truth instead of layering surface workarounds.
3. **Clean-room hygiene**: Keep tracked `.claude/settings.json` empty (`{}\n`, 3 bytes); place opt-in local overrides in `.claude/settings.local.json` (see `.claude/settings.example.json`). Preserve Apache-2.0 `LICENSE`, `NOTICE`, and `THIRD_PARTY_NOTICES.md`.
4. **Plain Markdown knowledge hub**: Use standard POSIX relative links inside `knowledge/` (`index.md`, `raw/`, `wiki/`, `rules/`) with zero proprietary wiki extensions. Keep Mermaid diagrams vertical (`flowchart TD`) and `<= 79` columns per line.
5. **Skill catalog**: 40 core skeleton procedures plus 12 optional explicit-invocation procedures live under [skills/INDEX.md](skills/INDEX.md). `pwos-evidence-gates` is the canonical evidence-gate procedure (no legacy compatibility alias).
6. **Zero telemetry & explicit execution**: `pwos ambition` is opt-in and performs zero network calls, zero workspace mutation, and zero model execution.

## Architecture & Verification Pointers

- Overview and CLI quickstart: [README.md](README.md)
- Portable infrastructure blueprint: [docs/architecture/portable-agent-infrastructure.md](docs/architecture/portable-agent-infrastructure.md)
- Terminal messaging protocol: [docs/terminal-messaging.md](docs/terminal-messaging.md)
- Tier-0 deterministic audit gates: `patchwork_os.harness_audit.audit_tier0_repository_gates`
- Method card (M1-M11): [docs/architecture/frontier-methods-m1-m11.md](docs/architecture/frontier-methods-m1-m11.md)
- Never hardcode: every skeleton CLI resolves `config-json < input-json < --set` through `patchwork_os.config_loader.resolve_locked_config`; run `pwos zero-hardcoding-lint --config-json config/zero_hardcoding_lint.example.json all` before committing.
