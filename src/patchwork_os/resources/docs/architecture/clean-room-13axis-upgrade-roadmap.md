# Patchwork-OS Clean-Room 13-Axis Upgrade Roadmap (Apache-2.0)

This architecture roadmap summarizes the generalized, domain-agnostic 13-axis clean-room evolution plan for `Patchwork-OS`. Every pattern is specified using Python standard library primitives, neutral `example-*` placeholders, and explicit `not_run` boundaries until live runtime acceptance is observed.

```mermaid
flowchart TD
  W1["Wave 1: Config + M1-M11"] --> W2["Wave 2: FS Safety + Hooks"]
  W2 --> W3["Wave 3: Cockpit v2 + Bus + ML-4"]
  W3 --> W4["Wave 4: Action Gate + Domain Viewer"]
  W4 --> W5["Wave 5: Cross-Family Audit + CAS"]
```

## 1. Foundation and Control-Plane Axes (Axes 1 to 8)

| Axis | Generalized Clean-Room Target | Load-Bearing Invariants |
| :--- | :--- | :--- |
| **1. Canonical Typed Input and Locked Config Pin** | `config_loader.py` + `cockpit_entry.py` | Strict `installed-config < --config < --input-json < --set` precedence; fail-closed `SECURITY_LOCKED_KEY_REFUSED`; duplicate JSON key rejection. |
| **2. Zero-Zombie Session Lifecycle** | `session_lifecycle.py` | Deterministic session-ID and birth binding; verified output artifact before atomic metadata write; fail-closed `--dry-run` / `--execute` reaping. |
| **3. Split-Plane Cockpit v2 and Review Loop** | `cockpit_entry.py` + `cockpit_contracts.py` | Loopback-only server and optional SSH `-N -L` tunnel; opt-in `trusted_loopback` document-navigation cookies; 3-tier launch permissions with RO guard; structured `pwos-report-v1` + ML-4 verification. |
| **4. Cross-Family Methods Card (M1 to M11)** | `cockpit_contracts.py` + `skills/pwos-deploy-v3/SKILL.md` | M1 verbatim intent separation; mechanical `3xPR`, `FRR`, and M2-M11 validation; mandatory distinct families (`composer != validator != synthesizer`); explicit `not_run:` disclosure; zero blank placeholders. |
| **5. Windowless Direct Exec Router** | `cockpit_entry.py` + `skills/pwos-runtime-ports/SKILL.md` | Direct `argv` arrays, `shell=False`, `CREATE_NO_WINDOW` on Windows, `stdin=DEVNULL`, UTF-8 raw bytes; eliminates nested shell quote stripping. |
| **6. Bare-Repo CAS Landing and Safe Sync** | `skills/pwos-branch-convergence/SKILL.md` | Expected-old-OID `--force-with-lease` CAS push to private bare mirrors; refuse symlinks, nested repos, and lock files; explicit `git -c core.symlinks=false` on SMB/CIFS. |
| **7. Paired-Control Regression Ratchet** | `skills/pwos-evidence-gates/SKILL.md` | Compare baseline control vs candidate over identical scope; enforce `new_red == 0` and `absolute_red == 0`. |
| **8. Pull-Only Session Message Bus** | `cockpit_contracts.py` + `skills/pwos-terminal-messaging/SKILL.md` | Per-launch `0600` bearer token isolated from operator auth; hash-chained durable `bus.jsonl`; TTL and stale-inbox guards; zero implicit keystroke injection. |

## 2. Operational Resilience and Safety Axes (Axes 9 to 13)

| Axis | Generalized Clean-Room Target | Load-Bearing Invariants |
| :--- | :--- | :--- |
| **9. Provider-Agnostic Regulated Action Gate** | `domain_cmd_store.py` + `fs_safety.py` | Strict `plan -> validate-preview -> record-receipt -> reconcile`; single-use `O_EXCL` + `fsync` reservations; symlink/junction confinement (`STATE_PATH_LINKED`/`STATE_PATH_ESCAPE`); public-only event emission. |
| **10. Single-Entry Loopback Service Launcher** | `cockpit_entry.py` + `domain_cmd_store.py` + `skills/pwos-domain-cmd/SKILL.md` | Reuse healthy loopback server; `--status`, `--audit-duplicates`, `--restart`, `--shutdown`, `--no-browser`; preserve `FOREIGN_HOST_PID_RECORD`; pre-action receipt gate freshness and hard-block checks. |
| **11. Pre-Execution Multi-Horizon Visual Gate** | `domain_cmd_store.py` + `artifact_renderer.py` + `skills/pwos-artifact-render/SKILL.md` | Offset-aware timestamp freshness with bounded future clock skew; closed-vocabulary passing verdicts vs unconditional hard block; deterministic offline HTML/SVG visual briefs (`>= #4A4A4A` stroke floor, zero external CDN). |
| **12. Content-Addressed Entity Evidence Graph** | `domain_cmd_store.py` | Immutable SHA-256 snapshots (`history/<sha256>.json`); atomic `latest.json` monotonic anti-rollback guard; read-back digest verification prior to HTTP projection. |
| **13. Cross-Runtime Hook and FS Safety Pack** | `fs_safety.py` + `tests/test_reference_skeleton.py` | Singular and plural subagent hook schema normalization with fail-closed mixed smuggling refusal; same-directory `NamedTemporaryFile` + `fsync` + `os.replace`; Win32 cloud-offline attribute guard (`0x1000`, `0x40000`, `0x400000`) before `read_bytes()`. |

## 3. Clean-Room Exclusion Gate and Resource Mirror Parity

1. **Zero Infrastructure or Identity Hardcodes**: Reject private hostnames, RFC1918 LAN prefixes, personal usernames, local drive literals, and private handles.
2. **Zero Private Domains**: Reject account numbers, financial tickers, medical records, employer-confidential names, session UUIDs, and live secrets.
3. **Zero External Telemetry or Media Residue**: Standalone visual briefs forbid external network assets and media playback tags.
4. **Package Resource Mirror Parity**: Every architecture document, template, and `skills/pwos-*/SKILL.md` mirrors byte-for-byte under `src/patchwork_os/resources/`.
