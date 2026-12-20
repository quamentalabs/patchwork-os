# Patchwork-OS Installation, Verification & Environment Guide

Patchwork-OS is a pure-stdlib Python (`>=3.11`) workflow library, CLI (`pwos`), and optional loopback web cockpit (`pwos cmd`). Its core runtime declares `dependencies = []` (zero third-party runtime dependencies), enabling deterministic installation and verification across online, offline, air-gapped, headless, and multi-adapter hosts.

If you are integrating Patchwork-OS into a **pre-existing repository or agent operating system**, verify a clean standalone run here first, then follow the 7-stage non-destructive merge procedure in `docs/architecture/assimilation-protocol.md` (available from a source checkout).

---

## 1. Prerequisites & Host Capability Census

Measure what the host actually provides before choosing an install tier. All commands below assume your current working directory (`cwd`) is the **Patchwork-OS repository checkout root** (`<patchwork_checkout>`, where `<patchwork_src> = <patchwork_checkout>/src`) unless stated otherwise:

| Capability | Requirement | Verification Command |
| --- | --- | --- |
| Python | `3.11+` (stdlib only for core) | `python3 --version` |
| Git | `2.30+` (worktree & diff verification) | `git --version` |
| Network | **Not required** for Tier 0 / Tier 1 | Offline-safe by design |
| `pip` / `pytest` | Optional (Tier 0 + stdlib verification need neither) | `python3 -m pip --version`; `python3 -m pytest --version` |
| Interactive TTY | Optional (needed only for live PTY attach) | `python3 -c "import sys; print(sys.stdin.isatty())"` |
| External AI CLIs | **0..N adapters** (optional; capability-routed) | Check binaries present on `PATH` |

> **POSIX Virtualenv Symlink Rule**: Never call `Path(sys.executable).resolve()` when spawning child Python processes from a virtual environment. Resolving the symlink bypasses `pyvenv.cfg` and silently drops the venv's `site-packages`. Always pass `sys.executable` verbatim.

---

## 2. Four-Tier Installation Ladder (Offline & Air-Gapped First)

Keep all virtual environments, wheelhouses, and demo workspaces **outside** `<patchwork_checkout>` (e.g., `../patchwork-venv`, `../wheelhouse`, `../patchwork-demo`) so the checkout stays clean.

### Tier 0 — Zero-Install, Zero-Network, Zero-`pip` Execution (Always Works)

Because Patchwork-OS has zero runtime dependencies, you can run the full CLI and stdlib verification directly from `<patchwork_checkout>` with **no `pip`, no `setuptools`, no `pytest`, and no network access**:

Linux / macOS (from `<patchwork_checkout>`):
```sh
PYTHONPATH=src python3 -X utf8 -B -m patchwork_os.cli --help
```

Windows PowerShell (from `<patchwork_checkout>`):
```powershell
$env:PYTHONPATH = "src"
python -X utf8 -B -m patchwork_os.cli --help
```

Use Tier 0 whenever the host lacks `pip`, lacks internet access, runs in a minimal container, or needs to audit/assimilate from a source checkout without modifying host Python environments.

### Tier 1 — Offline Wheelhouse Install (Air-Gapped Package Install)

1. On a connected staging host (from `<patchwork_checkout>`), build the wheel **outside** the checkout:
   ```sh
   python3 -m pip wheel --no-deps --wheel-dir ../wheelhouse .
   ```
2. Transfer `../wheelhouse` to the offline target host via your approved offline media or copy channel.
3. On the target host (requires `pip` or `uv` available locally; if neither exists, use **Tier 0**):
   ```sh
   python3 -m venv ../patchwork-venv
   ../patchwork-venv/bin/python -m pip install --no-index --find-links ../wheelhouse patchwork-os
   ```
   (With `uv`: `uv pip install --offline --no-index --find-links ../wheelhouse --python ../patchwork-venv/bin/python patchwork-os`.)

> **Wheel-only note**: A wheel installs the `patchwork_os` package and its packaged `resources/` mirror (`skills/`, `docs/`, `knowledge/`, `templates/`), but does **not** include repository-root `INSTALL.md`, `tests/`, or root lint/matrix example configs. For full repository assimilation and test verification, keep a source checkout `<patchwork_checkout>`.

### Tier 2 — Local Source Install Without Build Isolation

If installing directly from `<patchwork_checkout>` without network access (`--no-build-isolation --no-deps`), the target venv **must already contain `setuptools >= 68.0`**. In a fresh minimal venv without `setuptools`, `--no-build-isolation` fails immediately with `ModuleNotFoundError: No module named 'setuptools'`. When that occurs, switch to **Tier 0** (`PYTHONPATH=src`) or **Tier 1** (pre-built wheel).

### Tier 3 — Standard Online Install

Linux / macOS (from `<patchwork_checkout>`):
```sh
python3 -m venv ../patchwork-venv
../patchwork-venv/bin/python -m pip install .
```

Windows PowerShell (from `<patchwork_checkout>`):
```powershell
python -m venv ..\patchwork-venv
..\patchwork-venv\Scripts\python.exe -m pip install .
```
For the legacy Windows ConPTY extra only: `pip install ".[windows-terminal]"`.

---

## 3. Headless vs Interactive Verification Ladder

Run all commands below from `<patchwork_checkout>` (`cwd = <patchwork_checkout>`). Replace `PWOS_CMD` with `../patchwork-venv/bin/pwos` (installed Tier 1/3) or `PYTHONPATH=src python3 -X utf8 -B -m patchwork_os.cli` (Tier 0).

### Step 3.1 — Headless Core Gates (Run Everywhere, Including Air-Gapped & Non-TTY)

```sh
# 1. Anti-hardcoding and single-entrypoint hook hygiene
PWOS_CMD zero-hardcoding-lint --config-json config/zero_hardcoding_lint.example.json all

# 2. Packaged resource mirror parity (within <patchwork_checkout>)
PWOS_CMD resource-mirror --config-json config/resource_mirror.example.json check

# 3. Loopback cockpit doctor & smoke (ephemeral port; creates .patchwork/cmd under cwd)
PWOS_CMD cmd --config-json config/pwos_cmd.example.json doctor
PWOS_CMD cmd --config-json config/pwos_cmd.example.json smoke

# 4a. Pure-stdlib contract tests (works offline with NO pytest installed)
PYTHONPATH=src python3 -X utf8 -B -m unittest discover -s tests -p "test_deploy_plan_contract.py"

# 4b. Full test suite (when pytest is installed)
PYTHONPATH=src python3 -X utf8 -B -m pytest -q
```

> **CLI Flag Grammar (Exact Contract)**:
> - **Top-level workspace verbs** (`init`, `doctor`, `attach-external`, `run`, `status`, `collect`, `close`, `input`, `hook`, `ambition`): pass `--root <workspace>` *before* the subcommand (e.g., `PWOS_CMD --root ../my-ws init`).
> - **Top-level config-backed verbs** (`serve`, `wait-decision`): pass `--root <workspace>` before the verb and `--config-json <path>` *after* the verb.
> - **Delegated subsystems** (`cmd`, `cockpit-v2`, `decision-cmd`, `tranche-binpack`, `calibrator`, `machine-sync`, `code-graph`, `self-evolution`, `zero-hardcoding-lint`, `resource-mirror`): pass `--config-json <path> [--input-json <path>] [--set key=value] <subcommand>` after the subsystem name. Security-locked keys refuse `--set` overrides (`pwos cmd` permits at most 1 `--set` override; `machine-sync` permits at most 2).
> - **`pwos cmd` workspace confinement**: `state_dir`, `host`, and `roots` (`{"wiki": "<rel>", "code": "<rel>"}`, both keys required) are `security_locked_keys` resolved relative to `cwd`. To run `pwos cmd` against another directory, `cd` into that directory and pass a custom `--config-json <file>` whose `state_dir` and `roots` stay confined inside `cwd`.

### Step 3.2 — Optional Interactive PTY & Echo Lifecycle Checks

- **Order requirement for `pwos doctor`**: Always run `PWOS_CMD --root <workspace> init` **before** `PWOS_CMD --root <workspace> doctor`; running `doctor` on an uninitialized directory fails with a missing `owner.json` error.
- **Headless `pwos doctor` semantics**: In a non-TTY subprocess or before configuring runtime launchers, `pwos doctor` reports unconfigured slots as `blocked` (`INTERACTIVE_TERMINAL_UNAVAILABLE` or `RUNTIME_NOT_CONFIGURED`). That reflects interactive PTY attach readiness only and is **not** a failure of the headless core gates in Step 3.1.
- **Installed end-to-end echo check (Tier 1 / Tier 3 only)**: After installing into a venv (`../patchwork-venv`), run:
  ```sh
  ../patchwork-venv/bin/python examples/local_echo.py --workspace ../patchwork-demo
  ```
  `examples/local_echo.py` requires the installed `pwos` console script entry point (Tier 1/3); it is not intended for Tier 0 (`PYTHONPATH=src`) runs.

---

## 4. Capability-Based Multi-Adapter & Multi-Family Routing

Patchwork-OS explicitly separates two distinct surfaces so hosts with fewer CLI binaries are never falsely blocked:

1. **Built-in interactive launcher slots (`pwos run` / `runtime_backend.py`)**: `cc`, `codex`, `agy`, `muse`.
2. **Dispatch-plan & capability-routing API (`patchwork_os.deploy_cli`)**:
   - `SUPPORTED_DEPLOY_RUNTIMES`: `("cc", "codex", "agy", "muse", "kiro", "custom_cli")`, plus arbitrary custom adapter IDs passed via the `allowed_runtimes` keyword argument to `plan_inter_cli_dispatch(..., model_override=..., allowed_runtimes=...)`.
   - **Adapter vs `model_family` decoupling**: `resolve_adapter_capabilities(inventory)` and `verify_cross_family_capability_routing(assignments)` evaluate independence by **`model_family`**, NOT by CLI binary count. Each inventory entry MUST include all three non-empty string keys: `{"adapter_id": str, "model_family": str, "model_id": str}` (entries missing any key are ignored).

### Exact Python API Invocation (Tier 0 / Offline-Ready)

```sh
PYTHONPATH=src python3 -X utf8 -B -c '
import json
from patchwork_os.deploy_cli import resolve_adapter_capabilities
inventory = [
    {"adapter_id": "adapter-alpha", "model_family": "family-one", "model_id": "model-a1"},
    {"adapter_id": "adapter-beta",  "model_family": "family-two", "model_id": "model-b1"},
    {"adapter_id": "adapter-beta",  "model_family": "family-three", "model_id": "model-c1"},
]
print(json.dumps(resolve_adapter_capabilities(inventory), indent=2))
'
```

### Exact Coverage Grades Returned by `verify_cross_family_capability_routing()`

| Available Distinct `model_family` / `model_id` on Host | Returned `coverage_grade` | `valid` | `cross_family_verified` |
| --- | --- | --- | --- |
| `distinct_families >= len(assignments)` (`>= 2` roles, e.g., 3 families across 1..N adapters) | `full_cross_family` | `true` | `true` |
| `2` distinct `model_family` values (distinct `composer` & `validator`) | `partial_cross_family` | `true` | `true` |
| `1` `model_family` with 2 distinct `model_id`s for `composer` & `validator` | `degraded_same_family_distinct_session` | `true` | `false` |
| `1` `model_family` with a single role assigned | `single_family_only` | `true` | `false` |
| Identical `(adapter_id, model_family, model_id)` for `composer` & `validator` | `self_validation_rejected` (`SELF_VALIDATION_FORBIDDEN`) | `false` | `false` |

---

## 5. Persistent Loopback Server & Cross-OS Operational Invariants

- **Detached loopback server namespace (`srv-*`)**: Never leave a remote loopback cockpit daemon inside an ephemeral SSH subprocess. Run it inside a detached supervisor or dedicated `tmux` session named with a non-colliding prefix (`srv-*`), strictly outside agent pane prefixes (`ck2-*`), so agent pane discovery never self-captures the server.
- **Post-restart token refresh**: Restarting the loopback server rotates its private local API token. Immediately stop any pre-restart decision waiter holding the old token and re-arm against the fresh token and latest sequence number.
- **Cross-OS Git worktree cleanup**: On Windows, `.git/objects/` files carry read-only attributes that break bare `shutil.rmtree()`. Use read-only-safe removal (`patchwork_os.cockpit_v2_runtime._rmtree_readonly_safe`).
- **Hybrid host vs container isolation**: Keep the core runtime venv pure stdlib. Isolate heavy GPU or native-`.so` stacks in dedicated venvs or containers (`uid:gid` bind-mounted). See `docs/architecture/hybrid-venv-docker-isolation.md`.
- **Private state directories (`0o700`)**: Keep `.patchwork/` excluded from Git (via `.git/info/exclude` or `.gitignore`) and restrict permissions (`chmod 0700 <workspace>/.patchwork` on POSIX).

---

## 6. Next Step: Integrating Into an Existing Repository

Follow the 7-stage non-destructive merge procedure in `docs/architecture/assimilation-protocol.md`.
