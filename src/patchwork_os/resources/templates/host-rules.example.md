# Host rules (example runtime instruction file)

Copy this file to a runtime instruction location (for example a project `CLAUDE.md`
or `AGENTS.md`) to adopt host-rule management there. Everything outside the managed
block belongs to the person who owns the file and is never rewritten: line endings,
blank lines and unrelated sections survive byte for byte.

The managed block below is a placeholder. Its content is rendered per runtime from the
single source of truth, `config/machine_sync/host-rules.example.json`, and never edited
by hand. A file without the markers is reported as `refuse_unmanaged` and left alone;
a file with duplicated or reversed markers is reported as `refuse_malformed`.

1. Point the runtime targets at this file through an input-json overlay.
2. Preview: `pwos machine-sync --config-json config/machine_sync.example.json --input-json <machine.json> sync`
   (dry run; prints one action per runtime and surface).
3. Apply: repeat the command with `--set execute=true`.
4. Verify: `pwos machine-sync --config-json config/machine_sync.example.json --input-json <machine.json> verify-parity`
   exits 0 only when every active surface was measured for every runtime and nothing drifted.

<!-- PWOS-HOST-RULES:BEGIN source=config/machine_sync/host-rules.example.json -->
Rendered by `pwos machine-sync sync`; do not edit inside this block.
<!-- PWOS-HOST-RULES:END -->
