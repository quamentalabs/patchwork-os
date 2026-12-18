# Frontier Methods M1-M11 (Synergetic Assimilation + Counterpart Limit Coverage)

This card is a neutral, generalized method set for agent-assisted engineering. Each
method pairs one practice with the limit that practice has on its own and the
counterpart that covers that limit. Apply it to the plan, to every worker brief and
to verification. The card is guidance; it grants no authority and proves nothing by
itself. Every claim made under it still needs an observed file, line, hash or command
output.

## How to read a row

- **Do this**: the practice.
- **Limit alone**: what the practice misses when used in isolation.
- **Cover the limit**: the counterpart that closes the gap. Using the practice
  without its counterpart is the most common failure this card prevents.

## Frame the Work

| ID | Do this | Limit alone | Cover the limit |
|---|---|---|---|
| M1 | Keep the originator's what and why verbatim; route disputed wording back to the originator. | A generated summary can silently become policy. | Keep received text separate from AI notes and record author, model, session and revision. |
| M2 | For ambiguous work derive a spec, then a plan naming affected files, dependencies, risks and proof. | A detailed plan can freeze incidental steps. | Fix only the ordering that matters; give the worker goal, why, pass criteria, budget and forbidden effects. |
| M3 | Route to current decisions and owners; retire stale guidance and state when each surviving rule applies. | A pointer can lead to an obsolete rule. | Re-check old steering against current authority and respect ownership and route limits. |
| M4 | Keep reversible work moving; protect other people's edits, secrets and irreversible external effects. | A call filter cannot constrain everything a command starts. | Isolate execution, check child and hook scope, and pause only the branch that needs approval. |

## Execute and Diagnose

| ID | Do this | Limit alone | Cover the limit |
|---|---|---|---|
| M5 | Let the worker choose permitted tools and delegation; try more effort before adding instructions. | Speed pressure wastes budget or leaves work incomplete. | Enforce agreed spend and retry limits in code and stop at budget with the remaining work named. |
| M6 | Return each failure to its producer with the specific failed condition; test a different explanation before re-polling. | A status or count may miss the cause. | Gather direct before and after evidence and check ownership before intervening. |
| M7 | Turn repeated mistakes into API boundaries or actionable lint; prevent new cases before cleaning old ones. | Static checks miss behavior. | Pair each check with fast local tests and deterministic fixtures that give useful failure output. |
| M8 | Exercise the real user flow; record target, revision, observed result and replayable output. | A happy path or diagram can miss a broken transition. | Check a failure case or invariant too, and run every branch through the same checks. |

## Decide and Learn

| ID | Do this | Limit alone | Cover the limit |
|---|---|---|---|
| M9 | Check milestones and final criteria; confirm that the failure path blocks completion. | A narrow green run can hide other failures. | Compare the same scope on base and change, keep failures visible and track residual work. |
| M10 | Have a fresh reviewer from another model family challenge the evidence; read and resolve the verdict. | A dispatched review can go unread. | Bind the result to the exact revision, return failed checks for repair, recheck, and keep human gates. |
| M11 | Close each branch with claim, source line or observed output, owner, decision and any `not_run` reason. | A report alone cannot prevent recurrence. | Save the case with expected results and replay it after skill, model or workflow changes. |

## Where Patchwork-OS wires each method

| ID | Mechanism in this repository |
|---|---|
| M1 | [templates/INTENT.example.md](../../templates/INTENT.example.md) keeps the verbatim intent apart from AI notes. |
| M2 | [pwos-feature-factory](../../skills/pwos-feature-factory/SKILL.md) starts from a RED baseline and a scoped plan. |
| M3 | [skills/INDEX.md](../../skills/INDEX.md) is the single current catalog; retired names are not aliased. |
| M4 | Every skeleton CLI is dry-run by default and refuses locked-key overrides. |
| M5 | Budgets and limits are config values (bus rate limits, tranche counts, retry caps). |
| M6 | Refusals carry stable codes so the producer can repair the exact condition. |
| M7 | `pwos zero-hardcoding-lint` plus the per-module test files. |
| M8 | Loopback self-tests and CLI roundtrips run the real entry points. |
| M9 | `verify-parity` exits 1 on drift; lint exits 1 on findings. |
| M10 | Validator and synthesizer families must differ from the composer family. |
| M11 | Hash-chained ledgers and `not_run` reasons in every receipt. |

## Flow

```mermaid
flowchart TD
  M1["M1 verbatim intent"] --> M2["M2 spec and plan"]
  M2 --> M3["M3 current authority"]
  M3 --> M4["M4 bounded effects"]
  M4 --> M5["M5 budgeted execution"]
  M5 --> M6["M6 failure returns to producer"]
  M6 --> M7["M7 lint plus local tests"]
  M7 --> M8["M8 real flow evidence"]
  M8 --> M9["M9 failure path blocks"]
  M9 --> M10["M10 cross-family review"]
  M10 --> M11["M11 revision-bound closure"]
  M11 --> M1
```
