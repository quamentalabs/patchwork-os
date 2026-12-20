# Hybrid Host-GPU & Containerized Native-Library Environment Isolation

## Separation Principle

Never install heavy scientific, CAD, FEA, or GPU packages into the base Python virtual environment that runs hooks, linters, cockpit servers, or unit tests.

1. **Core Control Venv**: Pure standard library + lightweight test runner only. Fast startup, deterministic hooks, zero native shared-library conflicts.
2. **Dedicated Host GPU / Scientific Venv**: When container GPU pass-through is unavailable, isolate GPU/ML scientific packages in a separate host virtual environment managed cleanly via `uv` or `venv` so the core control venv remains untouched.
3. **Containerized Native-`.so` Stack**: Toolchains requiring OS shared libraries absent from the host (e.g., headless OpenGL or geometry kernels) execute inside a pinned container image invoked with host `uid:gid` ownership (`-u $(id -u):$(id -g) -e HOME=/tmp`) and bind-mounted inputs/outputs. Rollback is a single image removal with zero host package drift.

## Cross-OS Worktree Portability

On Windows, `.git/objects/` files carry read-only permissions that cause standard `shutil.rmtree()` calls to fail during worktree cleanup. Every cross-OS cleanup utility must clear read-only bits before unlinking files (`patchwork_os.cockpit_v2_runtime._rmtree_readonly_safe`).
