# Non-Destructive Assimilation Protocol (Synergetic Integration & Counterpart Limit Coverage)

This protocol defines a repeatable, evidence-grounded procedure for integrating **Patchwork-OS** (from a source checkout `<patchwork_checkout>`, where `<patchwork_src> = <patchwork_checkout>/src`) into an **existing target repository** (`<target_repo>`) without clobbering existing rules, hooks, skills, configuration files, dirty edits, or untracked work.

The guiding principle is **Synergetic Assimilation + Counterpart Limit Coverage**: keep what `<target_repo>` already solves well, adopt Patchwork-OS modules only where they close concrete gaps, and prove zero unintended edits via preimage/postimage SHA-256 comparison.

> **Prerequisite**: Provision an isolated external `uv` virtual environment (`uv venv <venv_dir>` + `uv pip install --python <venv_py> "<patchwork_checkout>[dev]"`) and verify `<patchwork_checkout>` standalone via repository-root `INSTALL.md` before touching `<target_repo>`. Keep the venv outside both repositories so `<target_repo>`'s own Python environment has zero dependency drift. Full repository assimilation requires a source checkout.

---

## 1. Seven-Stage Non-Destructive Assimilation Sequence

### Stage 1 — Preimage Snapshot & Pre-Write Backup (Zero Writes to `<target_repo>`)

Before modifying ANY file inside `<target_repo>`, create an external scratch backup directory (`<scratch_dir>`, strictly outside both repositories) and record a complete preimage manifest covering **every tracked, dirty, and untracked file** (excluding `.git/`):

```sh
# Run from anywhere; writes ONLY into <scratch_dir>
python3 -X utf8 -B -c '
import hashlib, json, os, shutil, subprocess, sys
from pathlib import Path
target = Path(sys.argv[1]).resolve()
scratch = Path(sys.argv[2]).resolve()
scratch.mkdir(parents=True, exist_ok=True)
manifest = {}
for p in sorted(target.rglob("*")):
    if ".git" in p.parts or not p.is_file():
        continue
    rel = p.relative_to(target).as_posix()
    manifest[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
git_head = subprocess.check_output(["git", "-C", str(target), "rev-parse", "HEAD"], text=True).strip()
git_status = subprocess.check_output(["git", "-C", str(target), "status", "--porcelain=v1", "-uall"], text=True)
(scratch / "preimage_manifest.json").write_text(
    json.dumps({"head": git_head, "status": git_status, "files": manifest}, indent=2), encoding="utf-8"
)
# Backup all dirty and untracked files BEFORE any write so rollback never loses local work
backup_root = scratch / "preimage_dirty_backup"
for line in git_status.splitlines():
    raw_rel = line[3:].strip()
    if " -> " in raw_rel:
        raw_rel = raw_rel.split(" -> ", 1)[1]
    rel = raw_rel.strip(chr(34))
    src = target / rel
    if src.is_file():
        dst = backup_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
print(f"PREIMAGE_OK files={len(manifest)} head={git_head}")
' <target_repo> <scratch_dir>
```

> **Rollback Rule Recorded BEFORE Writes**: Never use `git reset --hard` or `git clean` on a dirty `<target_repo>`. To roll back any assimilation write, remove newly created assimilation files and restore modified files directly from `<scratch_dir>/preimage_dirty_backup` (or `git checkout -- <only_clean_tracked_paths>`), preserving pre-existing dirty edits and untracked files byte-for-byte.

### Stage 2 — Target & Host Capability Census

Inspect `<target_repo>` and the host environment (read-only):
- **Existing instruction & steering files**: `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.kiro/steering/*.md`, `.muse/AGENTS.md`, `.cursorrules`, or equivalent project rule files.
- **Existing hooks & skills**: `.claude/settings.json`, `hooks.json`, `.git/hooks/*`, `.agents/skills/*`, `.claude/skills/*`, `skills/*`.
- **Host capabilities**: OS, `uv` availability (note `uv venv` is pip-less by design), TTY vs headless mode, installed CLI adapters, and distinct `(adapter_id, model_family, model_id)` entries available per adapter.

### Stage 3 — Synergy vs Counterpart-Limit Classification Matrix

Classify every candidate subsystem into one explicit disposition before touching any file:

| Disposition | Meaning | Action |
| --- | --- | --- |
| `KEEP_TARGET` | `<target_repo>` already has a tested, stricter, or domain-specific implementation | Leave `<target_repo>` byte-for-byte intact |
| `ADOPT_PATCHWORK` | `<target_repo>` lacks this capability and Patchwork-OS provides a pure-stdlib deterministic module | Wire via `<patchwork_src>` (`PYTHONPATH`) or wheelhouse + target-specific config JSON |
| `FUSE_COMPLEMENTARY` | Both cover distinct failure modes (e.g., target hooks + Patchwork-OS byte-budget or anti-hardcoding lint) | Compose through one SSoT config; never maintain two diverging rule copies |
| `DEFER_CONFLICT` | Unresolved policy, schema, or file collision | Record explicitly with blocker evidence; do NOT overwrite or guess |

### Stage 4 — Namespace, Managed-Block & Collision Resolution Rules

1. **Unmanaged Markdown root files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`)**:
   - **Never overwrite** a pre-existing file that lacks managed markers.
   - If integrating rules into Markdown after explicit approval, use the exact HTML comment marker pair:
     ```markdown
     <!-- PATCHWORK-OS:BEGIN source=<rel_source_path> sha256=<16_hex_digest> -->
     ...projected compact content...
     <!-- PATCHWORK-OS:END -->
     ```
   - When the root file must remain strictly untouched, write compact rules to a sidecar file `<target_repo>/.patchwork/rules/patchwork-sidecar.md` (and note it as `DEFER_CONFLICT` or add a 1-line human-approved pointer).
2. **JSON hook configs (`.claude/settings.json`, `hooks.json`)**:
   - **Never inject HTML comment markers into JSON files.**
   - Default to `KEEP_TARGET` / `DEFER_CONFLICT` until an explicit structured JSON diff (adding only non-colliding hook entries) is reviewed and approved. Never clobber existing hooks.
3. **Colliding skills (`skills/<name>/SKILL.md`, `.agents/skills/<name>/SKILL.md`)**:
   - **Default policy is `KEEP_TARGET` (preserve colliding target skill byte-for-byte, zero overwrite).**
   - Non-colliding `pwos-*` skills may be referenced read-only from `<patchwork_checkout>/skills/` or copied non-destructively (never bare `cp -r`) into `<target_repo>`'s active skill root (`.agents/skills/`, `.claude/skills/`, or `skills/`), skipping any colliding directory:

```sh
python3 -X utf8 -B -c '
import shutil, sys
from pathlib import Path
src_root, dst_root = Path(sys.argv[1]), Path(sys.argv[2])
dst_root.mkdir(parents=True, exist_ok=True)
copied, skipped = [], []
for item in sorted(src_root.iterdir()):
    if not item.is_dir() or not (item / "SKILL.md").is_file():
        continue
    dst = dst_root / item.name
    if dst.exists():
        skipped.append(item.name)
    else:
        shutil.copytree(item, dst)
        copied.append(item.name)
print(f"SKILLS_SYNC copied={len(copied)} skipped_collisions={skipped}")
' <patchwork_checkout>/skills <target_repo>/skills
```
   - Only if the operator explicitly requests merging a colliding skill, generate a reviewable unified diff in `<scratch_dir>/skill_merge.patch` and apply it only after approval.
4. **Private `.patchwork/` isolation (without dirtying `<target_repo>/.gitignore`)**:
   - If running `pwos --root <target_repo> init`, exclude `.patchwork/` locally via `<target_repo>/.git/info/exclude` (so `<target_repo>` stays clean even when it has no tracked `.gitignore`) and lock permissions on POSIX:
     ```sh
     grep -qxF ".patchwork/" <target_repo>/.git/info/exclude 2>/dev/null || echo ".patchwork/" >> <target_repo>/.git/info/exclude
     chmod 0700 <target_repo>/.patchwork
     ```

### Stage 5 — Selective Modular Adoption & Capability-Based Routing

1. **Isolated `uv` Venv Wiring (Zero Target-Venv Pollution)**: Invoke Patchwork-OS via the external `<venv_dir>/bin/pwos` (or `<venv_py> -m patchwork_os.cli`, with `PYTHONPATH=<patchwork_src>` as a zero-install fallback) so `<target_repo>`'s own Python dependencies remain completely untouched. Never call bare `pip` inside a `uv`-managed venv; always use `uv pip install --python <venv_py> ...`.
2. **Capability Routing (Adapter vs `model_family` Decoupling)**: Pass the host's observed `(adapter_id, model_family, model_id)` inventory into `patchwork_os.deploy_cli.resolve_adapter_capabilities()` (see exact invocation and coverage grade table in `INSTALL.md` Section 4):
   - A host with 1 or 2 CLI binaries exposing `>= 3` distinct `model_family` values achieves `full_cross_family` (`composer != validator != synthesizer`).
   - Fewer distinct families degrade explicitly (`partial_cross_family`, `degraded_same_family_distinct_session`, or `single_family_only` with `cross_family_verified: false`); identical `(adapter_id, model_family, model_id)` self-validation fails closed (`SELF_VALIDATION_FORBIDDEN`).

### Stage 6 — Projection Byte-Budget, Frontmatter & Target-Scoped Lint Gates

1. **Create a target-combined runtime matrix JSON** (`<scratch_dir>/target-runtime-matrix.json`) modeled on `<patchwork_checkout>/config/runtime-customization-matrix.example.json`, replacing the example runtime names (`runtime-alpha..delta`) with `<target_repo>`'s actual active runtimes and measured `max_rule_file_bytes`.
2. **Run the exact Python API checks** (zero third-party dependencies, Tier 0 safe):
```sh
PYTHONPATH=<patchwork_src> python3 -X utf8 -B -c '
import json, sys
from pathlib import Path
from patchwork_os.runtime_matrix import (
    load_runtime_customization_matrix,
    check_projection_byte_budget,
    check_frontmatter_portability,
)
matrix = load_runtime_customization_matrix(Path(sys.argv[1]))
budget = matrix["ssot_policy"]["common_denominator_rule_bytes"]
rule_text = Path(sys.argv[2]).read_text(encoding="utf-8")
res_budget = check_projection_byte_budget(rule_text, max_bytes=budget, runtime_id=sys.argv[3])
fm_findings = []
target_root = Path(sys.argv[2]).parent
for sk in sorted(target_root.rglob("SKILL.md")):
    if ".git" in sk.parts:
        continue
    head = sk.read_text(encoding="utf-8", errors="ignore")[:1024]
    dmi = "disable-model-invocation: true" in head.lower()
    chk = check_frontmatter_portability({"name": sk.parent.name, "disable-model-invocation": dmi}, matrix)
    if not chk["ok"]:
        fm_findings.extend(chk["findings"])
print(json.dumps({"budget": res_budget, "frontmatter_findings": fm_findings}, indent=2))
assert res_budget["ok"] and not fm_findings
' <scratch_dir>/target-runtime-matrix.json <target_repo>/AGENTS.md target-runtime
```
3. **Target-scoped anti-hardcoding & hook-sprawl lint**: Do **not** pass `<patchwork_checkout>/config/zero_hardcoding_lint.example.json` directly against `<target_repo>` (its `source_roots: ["src/patchwork_os"]` and `hook_roots: [".claude/helpers", "scripts/hooks", "hooks"]` are specific to Patchwork-OS and will fail with `SC001_REQUIRED_ROOT_MISSING`). Instead, **copy `<patchwork_checkout>/config/zero_hardcoding_lint.example.json` to `<scratch_dir>/target-lint.json`** (preserving its required header, `security_locked_keys`, `repo_root`, and `runtime_prefixes`), set `hardcode.source_roots` to `<target_repo>`'s real source dirs (e.g., `["src"]`), and align `hook_sprawl.hook_roots` and `hook_sprawl.optional_roots` together (if `<target_repo>` has no hook-script directories yet, set **both** `hook_roots: []` and `optional_roots: []` so `OPTIONAL_ROOT_NOT_IN_SCOPE` is never triggered), then run:
   ```sh
   PYTHONPATH=<patchwork_src> python3 -X utf8 -B -m patchwork_os.cli zero-hardcoding-lint      --config-json <scratch_dir>/target-lint.json --set repo_root=<target_repo> all
   ```
   (`pwos resource-mirror check` applies only to `<patchwork_checkout>` itself or targets that explicitly adopt packaged resource mirroring.)

### Stage 7 — Post-Assimilation Preimage Diff Audit & Offline-Capable Verification

1. **Verify zero unintended edits against the Stage 1 manifest**:
```sh
python3 -X utf8 -B -c '
import hashlib, json, sys
from pathlib import Path
target = Path(sys.argv[1]).resolve()
pre = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))["files"]
approved = set(sys.argv[3:])
unexpected = []
for rel, old_sha in pre.items():
    if rel in approved:
        continue
    p = target / rel
    if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != old_sha:
        unexpected.append(rel)
unexpected_added = []
for p in sorted(target.rglob("*")):
    if ".git" in p.parts or ".patchwork" in p.parts or not p.is_file():
        continue
    rel = p.relative_to(target).as_posix()
    if rel not in pre and rel not in approved:
        unexpected_added.append(rel)
assert not unexpected and not unexpected_added, f"UNEXPECTED_CHANGES:modified={unexpected}:added={unexpected_added}"
print(f"POSTIMAGE_VERIFIED untouched={len(pre) - len(approved)} unexpected_modified=0 unexpected_added=0")
' <target_repo> <scratch_dir>/preimage_manifest.json [approved_rel_path_1 ...]
```
*(Pass any intentionally modified or newly added relative paths—such as copied `skills/pwos-*/SKILL.md`—as trailing arguments after `preimage_manifest.json`.)*
2. **Run verification (via isolated `uv` venv `pytest` + CLI gates)**:
   - Run `<target_repo>`'s own test suite if present (if `<target_repo>` has no test suite yet, record `target_tests: absent` explicitly).
   - Run the Patchwork-OS assimilation stress suite from the isolated `uv` venv (`<venv_py>`, installed via `uv pip install --python <venv_py> "<patchwork_checkout>[dev]"`):
     ```sh
     <venv_py> -X utf8 -B -m pytest -q <patchwork_checkout>/tests/test_cold_install_and_assimilation_stress.py
     ```
   - *(Fallback if running zero-install without `pytest`)*: run `PYTHONPATH=<patchwork_src> python3 -X utf8 -B -m unittest discover -s <patchwork_checkout>/tests -p "test_deploy_plan_contract.py"` plus `zero-hardcoding-lint` and `resource-mirror check`.
3. **Confirm rollback readiness**: Keep `<scratch_dir>/preimage_manifest.json` and `<scratch_dir>/preimage_dirty_backup` until the operator signs off on the integration.

---

## 2. Empirical Integration Antipatterns Catalog

Every item below reflects an empirically observed failure mode caught during isolated verification:

| Antipattern ID | Failure Mode | Deterministic Countermeasure |
| --- | --- | --- |
| `silent-rule-tail-truncation` | Verbose rule projections exceed a runtime's ~24 KB truncation cliff, silently cutting off newly added trailing rules | Compact projection mode + `PROJECTION_OVER_BUDGET` fail-closed byte cap (`<= 18 KB`) + linked provenance ledger |
| `single-runtime-spec-as-ssot` | Treating one runtime's customization guide as the repository SSoT breaks parity on other runtimes | Declare all runtime limits in one `runtime-customization-matrix` JSON; demote vendor guides to constraint inputs |
| `cross-runtime-frontmatter-vanish` | Setting `disable-model-invocation: true` hides skills completely on model-discovered runtimes | Run `check_frontmatter_portability()` before publishing shared skills |
| `adapter-count-conflated-with-family-diversity` | Blocking cross-family workflows solely because fewer than 3 CLI binaries exist, even when one adapter hosts multiple distinct model families | Evaluate independence on `(adapter_id, model_family, model_id)` via `verify_cross_family_capability_routing()` |
| `bare-pip-in-uv-venv-and-editable-mismatch` | Running `python -m pip` inside a pip-less `uv venv` fails with `No module named pip`; running `examples/local_echo.py` against an editable `-e .` install fails the packaged-resources check | Route all installs through `uv pip install --python <venv-python> ".[dev]"` (non-editable for `local_echo.py` verification; `-e` for source dev) |
| `headless-doctor-false-alarm` | Treating `pwos doctor` `INTERACTIVE_TERMINAL_UNAVAILABLE` in a non-TTY subprocess as an installation failure | Separate headless core gates (`zero-hardcoding-lint`, `cmd doctor/smoke`, `unittest`/`pytest`) from interactive PTY attach |
| `destructive-unmanaged-overwrite` | Overwriting pre-existing `AGENTS.md`, `CLAUDE.md`, JSON hook configs, colliding skills, or dirty work via `git reset` | Snapshot all files + dirty backup in Stage 1; keep colliding targets intact by default; never use `git reset --hard` on dirty trees |
| `ephemeral-ssh-popen-daemon` | Launching a loopback server inside a one-shot SSH session causes silent server death on exit, or collides with `ck2-*` pane filters | Run in a detached supervisor/`tmux` session under a non-colliding `srv-*` namespace |
| `stale-token-waiter-after-restart` | Leaving an old decision waiter running after server restart (which rotates the local API token) causes silent hangs | Terminate pre-restart waiters immediately and re-arm against the fresh token and latest sequence |
| `windows-readonly-git-rmtree-fail` | Plain `shutil.rmtree()` fails on Windows read-only `.git/objects/*` during worktree reclaim | Always clear read-only permissions before unlink (`_rmtree_readonly_safe`) |
