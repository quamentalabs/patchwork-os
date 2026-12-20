# Staged Adoption Matrix for Established Systems (Brownfield B1-B12)

Patchwork-OS is engineered to integrate **non-destructively** into pre-existing engineering
repositories and agent workspaces of arbitrary maturity—without requiring a clean-slate
rewrite, clobbering existing hooks/rules/skills, polluting host virtual environments, or
corrupting uncommitted work.

This guide defines the **4-Phase Staged Adoption Protocol** and the **12-Archetype
Established-System Stress Matrix (`B1`..`B12`)**, verified continuously by
`tests/test_established_host_assimilation_matrix.py`.

## 1. Four-Phase Staged Adoption Protocol (Safe Entry for Any Existing System)

| Phase | Objective | Allowed Operations | Hard Invariant / Rollback Trigger |
| :--- | :--- | :--- | :--- |
| **Phase 0: Read-Only Preimage & Probe** | Inventory existing rules, hooks, skills, venvs, ports, and dirty WIP before writing a single byte. | `git status --porcelain > /tmp/pwos_pre.txt`, `PYTHONPATH=src python3 -B -m patchwork_os doctor`, `zero-hardcoding-lint --set repo_root=<target> all`, `route-inventory`. | Zero mutations to target repository; capture exact preimage hashes for every existing governance file. |
| **Phase 1: Sidecar Coexistence** | Install Patchwork-OS into an isolated external `uv` sidecar venv outside the target repo's `pyproject.toml`/`.venv` and verify zero conflicts. | `uv venv ~/venvs/pwos --python 3.12 && uv pip install --python ~/venvs/pwos/bin/python ".[dev]"`, `~/venvs/pwos/bin/python -B examples/local_echo.py --workspace /tmp/pwos-smoke-new` (non-editable wheel + fresh nonexistent dir). | Target `pyproject.toml`, `uv.lock`, `.venv/`, `.claude/settings.json`, `AGENTS.md`, `CLAUDE.md`, `MEMORY.md`, and host tests remain 100% byte-identical. |
| **Phase 2: Selective Subsystem Adoption** | Adopt only the subsystems delivering immediate gap coverage via 3-layer config (`config-json < input-json < --set`) and team overlay JSON. | Bind team-specific ports, hosts, and paths in `--input-json team_overlay.json`; run `pwos learn propose` (read-only proposal) and `pwos isolated-seat seal-kit` / `plan-launch`. | `LOCKED_KEY_OVERRIDE_REFUSED` protects security invariants; `PROJECTION_OVER_BUDGET` (18 KB), `FRONTMATTER_VANISH_HAZARD`, and `INDEX_DIRECT_EDIT_FORBIDDEN` block drift before any write. |
| **Phase 3: Cross-Family Gate & CAS Landing** | Verify edits via an independent model family (`composer != validator`), land via Compare-And-Swap (`--force-with-lease`), and prove clean rollback on fault. | `verify-result`, `render-residue-probe`, `resource-mirror check`, backup ref + `git push --force-with-lease=refs/heads/main:<old-oid>`. | Any `PARENT_TREE_CONTAMINATED`, `ANSWER_UNEDITED_PREIMAGE`, `KIT_INPUT_MUTATED`, `PROPOSAL_DIGEST_TAMPERED`, or stale CAS OID aborts with zero partial state left behind. |

## 2. Twelve-Archetype Established-System Matrix (`B1`..`B12`)

Choose the row(s) matching your current environment—complex hosts often combine several
archetypes simultaneously (for example `B2 + B5 + B7 + B9`):

| ID | Maturity Tier | Existing System Archetype | Primary Integration Risks | Deterministic Patchwork-OS Safeguard | Verified Refusal / Gate |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **B1** | Minimal | Bare Git repo with custom `AGENTS.md` and `scripts/` | Accidental overwrite of starter docs or scripts during `pwos init` | `pwos --root <repo> init` writes strictly inside `.patchwork/` and preserves every existing file verbatim | Preimage SHA-256 unchanged (`init_rc=0`) |
| **B2** | Single-Runtime | Claude-heavy repo with `.claude/settings.json` hooks, custom skills, and oversized `CLAUDE.md` (>18 KB) | Breaking existing hook chains, clobbering custom skills, silent tail truncation across runtimes | Non-clobbering init preserves `.claude/settings.json` & custom skills; `pwos learn` enforces 18 KB common-denominator budget | `PROJECTION_OVER_BUDGET` |
| **B3** | Single-Runtime | Multi-family CLI host (`kiro` + `cc`, 2 binaries hosting 3+ model families) with `.kiro/steering/` | Conflating binary count with family count; silent `auto` model drift; overwriting steering docs | `route-inventory` routes by `(adapter_id, model_family, model_id)` (`full_cross_family`); refuses implicit `auto`/`default` | `MODEL_EXPLICIT_REQUIRED`, `MODEL_NOT_IN_LIVE_CATALOG` |
| **B4** | Multi-Runtime Drift | Half-migrated repo with runtime-prefixed hook scripts (`claude_*.py`, `codex_*.py`) and non-portable frontmatter | Skill disappearance across runtimes (`disable-model-invocation: true`) and duplicated per-runtime hook sprawl | `zero-hardcoding-lint hook-sprawl` detects duplicate stems; `pwos learn` blocks vanish-hazard frontmatter | `HS001_RUNTIME_PREFIXED_DUPLICATE`, `FRONTMATTER_VANISH_HAZARD` |
| **B5** | Polyglot / Monorepo | Existing Python monorepo with its own `pyproject.toml`, `uv.lock`, `.venv/`, and `pytest` suite | Dependency conflict, `src/` namespace clash, or mutating host `pyproject.toml` | Sidecar `uv` venv installs `patchwork-os` (`dependencies = []`) alongside host code with zero changes to host `pyproject.toml` | Host `pytest` + `pwos` both `rc=0`; `pyproject.toml` SHA-256 unchanged |
| **B6** | Enterprise / Restricted | Proxy-polluted environment (`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`/`CLAUDECODE`) + pip-less `uv` venv | Loopback hijacking, missing `pip` crash, ambient session bleed into worker seats | `local_echo.py --workspace <fresh-dir>` runs cleanly on pip-less `uv` venv under polluted proxies; `plan-launch` emits full `env -u` strip list | `env_strip_vars` complete; `local_echo.py` refuses pre-existing dir |
| **B7** | Active WIP | Dirty Git worktree with uncommitted edits, staged changes, and untracked `.env` / credential files | Deleting operator WIP or leaking `.env` into an isolated worker kit | Preimage snapshot preserves WIP verbatim; `seal-kit` refuses `.env`/`.git`/private keys before writing any kit file | `KIT_FORBIDDEN_MARKER`, `PARENT_TREE_CONTAMINATED` |
| **B8** | Existing `pwos` | Older Patchwork-OS installation with custom team `--input-json` overlays upgrading in place | Losing local team config overrides or allowing overlays to weaken security locks | 3-layer config (`config < input < --set`) preserves team overlays while `security_locked_keys` fails closed on unsafe overrides | `LOCKED_KEY_OVERRIDE_REFUSED`, `UNKNOWN_SCHEMA_KEY` |
| **B9** | Live Services | Occupied local ports (`8765`, etc.) and live long-running tmux sessions (`srv-*`, `arena-*`, `operator-*`) | Port-bind crash (`EADDRINUSE`) or accidentally killing operator/service tmux sessions during reap | Port overridden cleanly via `--set port=<free>`; `protected_tmux_globs` isolates `srv-*`/`arena-*`/`operator-*` while auditing owned `seat-*` | `ORPHAN_SESSION_REMAINING` (owned `seat-*` only) |
| **B10** | Knowledge Vault | Pre-existing `MEMORY.md` index and curated architecture/pattern wiki notes | Direct corruption of `MEMORY.md` or unapproved autonomous mutation of curated knowledge | `pwos learn` defaults to `mutations_performed: false`, blocks direct `MEMORY.md` edits, and requires SHA-256 matched approval receipts | `INDEX_DIRECT_EDIT_FORBIDDEN`, `APPROVAL_RECEIPT_REQUIRED` |
| **B11** | Hybrid OS | Windows + WSL2 host with DrvFS `/mnt/<drive>` checkouts, CRLF files, and Windows PE + Linux ELF CLIs | Active kits on `/mnt/c` (chmod loss), CRLF `pipefail\r` shell crash, zero-tool edit contradiction | Refuses DrvFS active arenas; normalizes `charge.md` and `run_seat.sh` to LF-only; Mode-A zero-tool runner bundles `inputs/*` and extracts JSON `result` atomically | `DRVFS_ACTIVE_KIT_FORBIDDEN`, `runner_script_lf_only: true` |
| **B12** | High-Assurance / Rollback | Concurrent team repo with branch protection and fault injection (tampered digests, stale CAS push) | Half-applied upgrades, tampered approval receipts, or force-pushing over peer commits | `verify_approval` rejects tampered proposals; `git push --force-with-lease=refs/heads/main:<old-oid>` aborts cleanly preserving peer HEAD | `PROPOSAL_DIGEST_TAMPERED`, CAS push non-zero exit |

## 3. Verified Rollback & Cleanup Recipe (Any Phase)

If any check in Phase 0..3 fails or produces an unexpected refusal code:

1. **Before Phase 3 landing**: discard the isolated staging directory or branch and delete only the sidecar venv (`rm -rf ~/venvs/pwos` or `.venv`). Because Phases 0-2 never overwrite host governance files, target preimage hashes remain identical (`git status --porcelain` unchanged).
2. **After Phase 3 CAS landing**: restore the pre-merge backup ref recorded immediately before push:
   ```bash
   git push --force-with-lease="refs/heads/main:${NEW_OID}" origin "refs/backups/pre-pwos-adopt-${OLD_OID:0:8}:refs/heads/main"
   ```
3. **Seat cleanup**: confirm `tmux list-sessions -F "#S"` shows zero `seat-*` orphans while all `srv-*`, `arena-*`, and `operator-*` sessions remain untouched.
