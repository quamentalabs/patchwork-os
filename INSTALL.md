# Patchwork-OS Installation, Verification & Environment Guide

Patchwork-OS is a pure-stdlib Python (`>=3.11`) workflow library, CLI (`pwos`), and optional loopback web cockpit (`pwos cmd`). Its core runtime declares `dependencies = []` (zero third-party runtime dependencies), installing cleanly into an isolated `uv` or standard virtual environment in seconds.

If you are integrating Patchwork-OS into a **pre-existing repository or agent operating system**, verify a clean standalone install here first, then follow the 7-stage non-destructive merge procedure in `docs/architecture/assimilation-protocol.md` (from a source checkout).

---

## 1. Prerequisites & Host Capability Census

Measure what the host provides before installing. All commands below assume your current working directory (`cwd`) is the **Patchwork-OS repository checkout root** (`<patchwork_checkout>`, where `<patchwork_src> = <patchwork_checkout>/src`) unless noted otherwise:

| Capability | Requirement | Verification Command |
| --- | --- | --- |
| Python | `3.11+` (`stdlib` only for core) | `python3 --version` |
| `uv` (recommended) or `pip` | `uv` preferred for fast isolated venvs | `uv --version` (or `python3 -m pip --version`) |
| Git | `2.30+` (worktree & diff verification) | `git --version` |
| Interactive TTY | Optional (needed only for live PTY attach) | `python3 -c "import sys; print(sys.stdin.isatty())"` |
| External AI CLIs | **0..N adapters** (optional; capability-routed) | Check binaries present on `PATH` |

> **POSIX Virtualenv Symlink Rule**: Never call `Path(sys.executable).resolve()` when spawning child Python processes from a virtual environment. Resolving the symlink bypasses `pyvenv.cfg` and silently drops the venv's `site-packages`. Always pass `sys.executable` verbatim.

---

## 2. Installation Paths (`uv`-First Recommended)

Keep virtual environments, wheelhouses, and demo workspaces **outside** `<patchwork_checkout>` (e.g., `../patchwork-venv`, `../patchwork-demo`) so the repository checkout stays clean.

### Option A — Recommended: `uv`-Managed Virtual Environment (`uv venv` + `uv pip install`)

`uv` creates clean, fast, **pip-less** virtual environments by design. Install both `patchwork-os` and its `dev` test runner (`pytest`) in one command from `<patchwork_checkout>`:

Linux / macOS:
```sh
uv venv ../patchwork-venv
uv pip install --python ../patchwork-venv/bin/python ".[dev]"
```

Windows (PowerShell):
```powershell
uv venv ..\patchwork-venv
uv pip install --python ..\patchwork-venv\Scripts\python.exe ".[dev]"
```

> **Important `uv` Invariants**:
> 1. **Never run bare `pip` inside a `uv venv`**: A `uv`-created venv omits `pip` intentionally (`python -m pip` fails with `No module named pip`). Always route package operations through `uv pip install --python <venv-python> ...`.
> 2. **Non-editable (`.`) vs Editable (`-e .`)**: Use non-editable `uv pip install --python <venv-python> ".[dev]"` when verifying packaged `resources/` and `examples/local_echo.py`. Use editable `uv pip install --python <venv-python> -e ".[dev]"` during active source development (note that `examples/local_echo.py` intentionally rejects editable installs so it proves packaged `site-packages` resources work).
> 3. **Custom Indexes & System TLS**: If your host routes packages through an authorized internal mirror or corporate CA store, `uv` honors standard environment variables (`UV_DEFAULT_INDEX`, `UV_INDEX_URL`, `UV_NATIVE_TLS=true`) without modifying repository files.

### Option B — Standard `venv` + `pip`

Linux / macOS:
```sh
python3 -m venv ../patchwork-venv
../patchwork-venv/bin/python -m pip install ".[dev]"
```

Windows (PowerShell):
```powershell
python -m venv ..\patchwork-venv
..\patchwork-venv\Scripts\python.exe -m pip install ".[dev]"
```
For the legacy Windows ConPTY extra only: install `".[windows-terminal]"` (e.g., `uv pip install --python ..\patchwork-venv\Scripts\python.exe ".[dev,windows-terminal]"`).

### Option C — Fallback: Zero-Install (`PYTHONPATH=src`) or Pre-Built Wheelhouse

- **Zero-install (pure stdlib, no package install required)**:
  - Linux / macOS: `PYTHONPATH=src python3 -X utf8 -B -m patchwork_os.cli --help`
  - Windows PowerShell: `$env:PYTHONPATH = "src"; python -X utf8 -B -m patchwork_os.cli --help`
- **Offline wheelhouse (when network access is disabled)**: Build externally with `python3 -m pip wheel --no-deps --wheel-dir ../wheelhouse .` and install via `uv pip install --offline --no-index --find-links ../wheelhouse --python ../patchwork-venv/bin/python patchwork-os`. (Note: a wheel-only install omits repository-root `INSTALL.md`, `tests/`, and root config templates; keep a source checkout for full assimilation and test runs.)

---

## 3. Verification Ladder (Headless Core + Installed Echo Lifecycle)

Run all commands below from `<patchwork_checkout>` (`cwd = <patchwork_checkout>`). Export `PWOS_BIN=../patchwork-venv/bin/pwos` and `VENV_PY=../patchwork-venv/bin/python` on Linux/macOS (or `..\patchwork-venv\Scripts\pwos.exe` and `..\patchwork-venv\Scripts\python.exe` on Windows).

### Step 3.1 — Headless Core & Full Test Gates (Run Everywhere, Including Non-TTY)

```sh
# 1. Anti-hardcoding and single-entrypoint hook hygiene
"$PWOS_BIN" zero-hardcoding-lint --config-json config/zero_hardcoding_lint.example.json all

# 2. Packaged resource mirror parity (within <patchwork_checkout>)
"$PWOS_BIN" resource-mirror --config-json config/resource_mirror.example.json check

# 3. Loopback cockpit doctor & smoke (ephemeral port; creates .patchwork/cmd under cwd)
"$PWOS_BIN" cmd --config-json config/pwos_cmd.example.json doctor
"$PWOS_BIN" cmd --config-json config/pwos_cmd.example.json smoke

# 4. Full unit, contract, and assimilation stress test suite (installed via .[dev])
"$VENV_PY" -X utf8 -B -m pytest -q
```
*(Fallback when running zero-install without `pytest`: `PYTHONPATH=src python3 -X utf8 -B -m unittest discover -s tests -p "test_deploy_plan_contract.py"`.)*

> **CLI Flag Grammar (Exact Contract)**:
> - **Top-level workspace verbs** (`init`, `doctor`, `attach-external`, `run`, `status`, `collect`, `close`, `input`, `hook`, `ambition`): pass `--root <workspace>` *before* the subcommand (e.g., `"$PWOS_BIN" --root ../my-ws init`).
> - **Top-level config-backed verbs** (`serve`, `wait-decision`): pass `--root <workspace>` before the verb and `--config-json <path>` *after* the verb.
> - **Delegated subsystems** (`cmd`, `cockpit-v2`, `decision-cmd`, `tranche-binpack`, `calibrator`, `machine-sync`, `code-graph`, `self-evolution`, `zero-hardcoding-lint`, `resource-mirror`): pass `--config-json <path> [--input-json <path>] [--set key=value] <subcommand>` after the subsystem name. Security-locked keys refuse `--set` overrides (`pwos cmd` permits at most 1 `--set` override; `machine-sync` permits at most 2).
> - **`pwos cmd` workspace confinement**: `state_dir`, `host`, and `roots` (`{"wiki": "<rel>", "code": "<rel>"}`, both keys required) are `security_locked_keys` resolved relative to `cwd`. To run `pwos cmd` against another directory, `cd` into that directory and pass a custom `--config-json <file>` whose `state_dir` and `roots` stay confined inside `cwd`.

### Step 3.2 — Installed Echo Lifecycle & Optional Interactive PTY Check

- **End-to-end local echo verification (requires non-editable install from Option A or B)**:
  ```sh
  "$VENV_PY" -X utf8 -B examples/local_echo.py --workspace ../patchwork-demo
  ```
  Prints a JSON receipt with `"status": "passed"`, `packaged_skill_count`, `transcript_sha256`, and `"lease_released": true` without requiring any vendor AI CLI. Use a fresh `../patchwork-demo` directory per run.
- **Order requirement for `pwos doctor`**: Always run `"$PWOS_BIN" --root <workspace> init` **before** `"$PWOS_BIN" --root <workspace> doctor`; running `doctor` on an uninitialized directory fails with a missing `owner.json` error.
- **Headless `pwos doctor` semantics**: In a non-TTY subprocess or before configuring runtime launchers, `pwos doctor` reports unconfigured slots as `blocked` (`INTERACTIVE_TERMINAL_UNAVAILABLE` or `RUNTIME_NOT_CONFIGURED`). That reflects interactive PTY attach readiness only and is **not** a failure of the headless core gates in Step 3.1.

---

## 4. Capability-Based Multi-Adapter & Multi-Family Routing

Patchwork-OS explicitly separates two distinct surfaces so hosts with fewer CLI binaries are never falsely blocked:

1. **Built-in interactive launcher slots (`pwos run` / `runtime_backend.py`)**: `cc`, `codex`, `agy`, `muse`.
2. **Dispatch-plan & capability-routing API (`patchwork_os.deploy_cli`)**:
   - `SUPPORTED_DEPLOY_RUNTIMES`: `("cc", "codex", "agy", "muse", "kiro", "custom_cli")`, plus arbitrary custom adapter IDs passed via the `allowed_runtimes` keyword argument to `plan_inter_cli_dispatch(..., model_override=..., allowed_runtimes=...)`.
   - **Adapter vs `model_family` decoupling**: `resolve_adapter_capabilities(inventory)` and `verify_cross_family_capability_routing(assignments)` evaluate independence by **`model_family`**, NOT by CLI binary count. Each inventory entry MUST include all three non-empty string keys: `{"adapter_id": str, "model_family": str, "model_id": str}` (entries missing any key are ignored).

### Exact Python API Invocation

```sh
python3 -X utf8 -B -c '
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
*(Run with `"$VENV_PY"` after Option A/B install, or prefix `PYTHONPATH=src` for Option C.)*

### Exact Coverage Grades Returned by `verify_cross_family_capability_routing()`

| Available Distinct `model_family` / `model_id` on Host | Returned `coverage_grade` | `valid` | `cross_family_verified` |
| --- | --- | --- | --- |
| `distinct_families >= len(assignments)` (`>= 2` roles, e.g., 3 families across 1..N adapters) | `full_cross_family` | `true` | `true` |
| `2` distinct `model_family` values across `>= 3` roles (distinct `composer` & `validator`; `synthesizer` reuses a family) | `partial_cross_family` | `true` | `true` |
| `1` `model_family` with 2 distinct `model_id`s for `composer` & `validator` | `degraded_same_family_distinct_session` | `true` | `false` |
| `1` `model_family` with a single role assigned | `single_family_only` | `true` | `false` |
| Identical `(adapter_id, model_family, model_id)` for `composer` & `validator` | `self_validation_rejected` (`SELF_VALIDATION_FORBIDDEN`) | `false` | `false` |

---

## 5. Persistent Loopback Server & Cross-OS Operational Invariants

- **Detached loopback server namespace (`srv-*`)**: Never leave a remote loopback cockpit daemon inside an ephemeral SSH subprocess. Run it inside a detached supervisor or dedicated `tmux` session named with a non-colliding prefix (`srv-*`), strictly outside agent pane prefixes (`ck2-*`), so agent pane discovery never self-captures the server.
- **Post-restart token refresh**: Restarting the loopback server rotates its private local API token. Immediately stop any pre-restart decision waiter holding the old token and re-arm against the fresh token and latest sequence number.
- **Cross-OS Git worktree cleanup**: On Windows, `.git/objects/` files carry read-only attributes that break bare `shutil.rmtree()`. Use read-only-safe removal (`patchwork_os.cockpit_v2_runtime._rmtree_readonly_safe`).
- **Hybrid host vs container isolation**: Keep the core runtime venv pure stdlib + test runner. Isolate heavy GPU or native-`.so` stacks in dedicated `uv` venvs or containers (`uid:gid` bind-mounted). See `docs/architecture/hybrid-venv-docker-isolation.md`.
- **Private state directories (`0o700`)**: Keep `.patchwork/` excluded from Git (via `.git/info/exclude` or `.gitignore`) and restrict permissions (`chmod 0700 <workspace>/.patchwork` on POSIX).

---

## 6. Next Step: Integrating Into an Existing Repository

Follow the 7-stage non-destructive merge procedure in `docs/architecture/assimilation-protocol.md`.

## 7. Universal Bilingual Guide & Isolated WSL Seat Deployment

- Interactive OS-agnostic guide (`Windows` / `WSL2` / `macOS` / `Linux`, English default + `<ENG / KOR>` toggle): `docs/guides/patchwork-os-install-and-architecture-guide.html` (Markdown mirror: `docs/guides/patchwork-os-install-and-architecture-guide.md`).
- Single- and multi-machine WSL zero-context sealed-kit seats (`cc`, `kiro`, `custom_cli`): `docs/architecture/isolated-seat-wsl-deploy.md` and `pwos isolated-seat --config-json config/isolated_seat.example.json contract`.
- Cross-runtime mirror-parity learning persistence: `pwos learn --config-json config/learn_engine.example.json contract`.

## 8. Staged Adoption on Established Systems (Brownfield B1-B12)

- Pre-existing repositories, custom hooks, multi-runtime drift, existing `pyproject.toml`/`uv.lock`, proxy-polluted hosts, dirty Git WIP, occupied ports, and rollback drills: see `docs/architecture/established-host-migration-matrix.md` and run `pytest tests/test_established_host_assimilation_matrix.py`.
