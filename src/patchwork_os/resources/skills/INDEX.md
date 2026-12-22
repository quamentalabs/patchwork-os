---
title: Patchwork-OS Canonical Skill Skeleton Procedures
layer: skills
namespace_prefix: pwos-
license: Apache-2.0
---

# Patchwork-OS Canonical Skill Skeleton Procedures (skills/pwos-*)

This catalog contains 40 core procedures and 17 optional procedures.
The optional procedures run only on explicit invocation. Use
[pwos-setup](pwos-setup/SKILL.md) to configure the default `pwos-*`
namespace, choose a custom prefix or use unprefixed names.
The table lists each canonical name, short alias and source file.

| Canonical Skill ID | Short Alias | Tier | Category | Canonical Skeleton Procedure |
| :--- | :--- | :--- | :--- | :--- |
| pwos-setup | setup | tier-0-bootstrap-gate | initialization-and-rebranding | [pwos-setup/SKILL.md](pwos-setup/SKILL.md) |
| pwos-grilling | grilling | tier-1-epistemic-gate | discovery-and-alignment | [pwos-grilling/SKILL.md](pwos-grilling/SKILL.md) |
| pwos-quarry | quarry | tier-1-epistemic-gate | requirement-extraction | [pwos-quarry/SKILL.md](pwos-quarry/SKILL.md) |
| pwos-deconstruct | deconstruct | tier-1-epistemic-gate | epistemic-analysis | [pwos-deconstruct/SKILL.md](pwos-deconstruct/SKILL.md) |
| pwos-persona-agent | persona-agent | tier-1-epistemic-gate | agent-setup-and-elicitation | [pwos-persona-agent/SKILL.md](pwos-persona-agent/SKILL.md) |
| pwos-crucible | crucible | tier-2-methodology-shim | adversarial-hardening | [pwos-crucible/SKILL.md](pwos-crucible/SKILL.md) |
| pwos-systematic-debugging | systematic-debugging | tier-2-methodology-shim | debugging-and-remediation | [pwos-systematic-debugging/SKILL.md](pwos-systematic-debugging/SKILL.md) |
| pwos-tdd | tdd | tier-2-methodology-shim | build-discipline | [pwos-tdd/SKILL.md](pwos-tdd/SKILL.md) |
| pwos-stdd | stdd | tier-3-high-order-lifecycle | autonomous-lifecycle | [pwos-stdd/SKILL.md](pwos-stdd/SKILL.md) |
| pwos-evidence-gates | evidence-gates | tier-2-methodology-shim | governance-and-verification | [pwos-evidence-gates/SKILL.md](pwos-evidence-gates/SKILL.md) |
| pwos-wfc | wfc | tier-3-high-order-lifecycle | orchestration-and-synthesis | [pwos-wfc/SKILL.md](pwos-wfc/SKILL.md) |
| pwos-runtime-dispatch | runtime-dispatch | tier-1-execution-gate | cross-runtime-orchestration | [pwos-runtime-dispatch/SKILL.md](pwos-runtime-dispatch/SKILL.md) |
| pwos-deploy-cli | deploy-cli | tier-3-high-order-lifecycle | cross-runtime-dispatch | [pwos-deploy-cli/SKILL.md](pwos-deploy-cli/SKILL.md) |
| pwos-session-lifecycle | session-lifecycle | tier-1-lifecycle-gate | session-continuity-and-messaging | [pwos-session-lifecycle/SKILL.md](pwos-session-lifecycle/SKILL.md) |
| pwos-terminal-messaging | terminal-messaging | tier-1-execution-gate | cross-terminal-messaging | [pwos-terminal-messaging/SKILL.md](pwos-terminal-messaging/SKILL.md) |
| pwos-mcp-bridge | mcp-bridge | tier-0-progressive-bridge | tool-bridge-and-context-efficiency | [pwos-mcp-bridge/SKILL.md](pwos-mcp-bridge/SKILL.md) |
| pwos-browser-vla | browser-vla | tier-1-visual-gate | browser-vla-and-visual-verification | [pwos-browser-vla/SKILL.md](pwos-browser-vla/SKILL.md) |
| pwos-harness-audit | harness-audit | tier-0-deterministic-gate | governance-and-harness-verification | [pwos-harness-audit/SKILL.md](pwos-harness-audit/SKILL.md) |
| pwos-rea | rea | tier-2-methodology-shim | reverse-engineering-and-roundtrip | [pwos-rea/SKILL.md](pwos-rea/SKILL.md) |
| pwos-artifact-forensics | artifact-forensics | tier-2-methodology-shim | reverse-engineering-and-roundtrip | [pwos-artifact-forensics/SKILL.md](pwos-artifact-forensics/SKILL.md) |
| pwos-branch-convergence | branch-convergence | tier-2-methodology-shim | branch-convergence | [pwos-branch-convergence/SKILL.md](pwos-branch-convergence/SKILL.md) |
| pwos-browser-bridge | browser-bridge | tier-2-methodology-shim | browser-driving | [pwos-browser-bridge/SKILL.md](pwos-browser-bridge/SKILL.md) |
| pwos-change-review | change-review | tier-2-methodology-shim | review-and-verification | [pwos-change-review/SKILL.md](pwos-change-review/SKILL.md) |
| pwos-code-atlas | code-atlas | tier-2-methodology-shim | code-intelligence | [pwos-code-atlas/SKILL.md](pwos-code-atlas/SKILL.md) |
| pwos-completion-check | completion-check | tier-2-methodology-shim | review-and-verification | [pwos-completion-check/SKILL.md](pwos-completion-check/SKILL.md) |
| pwos-delivery-line | delivery-line | tier-2-methodology-shim | delivery-and-gates | [pwos-delivery-line/SKILL.md](pwos-delivery-line/SKILL.md) |
| pwos-design-dialogue | design-dialogue | tier-2-methodology-shim | planning-and-convergence | [pwos-design-dialogue/SKILL.md](pwos-design-dialogue/SKILL.md) |
| pwos-evidence-ledger | evidence-ledger | tier-2-methodology-shim | evidence-and-records | [pwos-evidence-ledger/SKILL.md](pwos-evidence-ledger/SKILL.md) |
| pwos-experience-loop | experience-loop | tier-2-methodology-shim | learning-and-retirement | [pwos-experience-loop/SKILL.md](pwos-experience-loop/SKILL.md) |
| pwos-local-sensor | local-sensor | tier-2-methodology-shim | sensing-and-steering | [pwos-local-sensor/SKILL.md](pwos-local-sensor/SKILL.md) |
| pwos-memory-hub | memory-hub | tier-2-methodology-shim | memory-and-records | [pwos-memory-hub/SKILL.md](pwos-memory-hub/SKILL.md) |
| pwos-parallel-work | parallel-work | tier-2-methodology-shim | routing-and-orchestration | [pwos-parallel-work/SKILL.md](pwos-parallel-work/SKILL.md) |
| pwos-plan-authoring | plan-authoring | tier-2-methodology-shim | planning-and-convergence | [pwos-plan-authoring/SKILL.md](pwos-plan-authoring/SKILL.md) |
| pwos-plan-convergence | plan-convergence | tier-2-methodology-shim | planning-and-convergence | [pwos-plan-convergence/SKILL.md](pwos-plan-convergence/SKILL.md) |
| pwos-plan-execution | plan-execution | tier-2-methodology-shim | planning-and-convergence | [pwos-plan-execution/SKILL.md](pwos-plan-execution/SKILL.md) |
| pwos-role-catalog | role-catalog | tier-2-methodology-shim | roles-and-identity | [pwos-role-catalog/SKILL.md](pwos-role-catalog/SKILL.md) |
| pwos-runtime-ports | runtime-ports | tier-2-methodology-shim | runtime-and-ports | [pwos-runtime-ports/SKILL.md](pwos-runtime-ports/SKILL.md) |
| pwos-session-ownership | session-ownership | tier-2-methodology-shim | sessions-and-leases | [pwos-session-ownership/SKILL.md](pwos-session-ownership/SKILL.md) |
| pwos-skill-authoring | skill-authoring | tier-2-methodology-shim | skills-and-packages | [pwos-skill-authoring/SKILL.md](pwos-skill-authoring/SKILL.md) |
| pwos-workflow-router | workflow-router | tier-2-methodology-shim | routing-and-orchestration | [pwos-workflow-router/SKILL.md](pwos-workflow-router/SKILL.md) |
| pwos-ambition | ambition | tier-1-epistemic-gate | bounded-ambition-briefing | [pwos-ambition/SKILL.md](pwos-ambition/SKILL.md) |
| pwos-cockpit-cmd | cockpit-cmd | tier-1-execution-gate | operations-and-control-plane | [pwos-cockpit-cmd/SKILL.md](pwos-cockpit-cmd/SKILL.md) |
| pwos-domain-cmd | domain-cmd | tier-2-methodology-shim | domain-observability | [pwos-domain-cmd/SKILL.md](pwos-domain-cmd/SKILL.md) |
| pwos-artifact-render | artifact-render | tier-2-methodology-shim | visualization-and-reporting | [pwos-artifact-render/SKILL.md](pwos-artifact-render/SKILL.md) |
| pwos-deploy-v3 | deploy-v3 | tier-3-high-order-lifecycle | cross-runtime-verification | [pwos-deploy-v3/SKILL.md](pwos-deploy-v3/SKILL.md) |
| pwos-hybrid-vla | hybrid-vla | tier-1-visual-gate | browser-vla-and-visual-verification | [pwos-hybrid-vla/SKILL.md](pwos-hybrid-vla/SKILL.md) |
| pwos-decision-cmd | decision-cmd | tier-2-methodology-shim | decision-and-allocation-planning | [pwos-decision-cmd/SKILL.md](pwos-decision-cmd/SKILL.md) |
| pwos-machine-sync | machine-sync | tier-1-execution-gate | operations-and-control-plane | [pwos-machine-sync/SKILL.md](pwos-machine-sync/SKILL.md) |
| pwos-code-graph | code-graph | tier-2-methodology-shim | code-intelligence | [pwos-code-graph/SKILL.md](pwos-code-graph/SKILL.md) |
| pwos-self-evolution | self-evolution | tier-2-methodology-shim | learning-and-retirement | [pwos-self-evolution/SKILL.md](pwos-self-evolution/SKILL.md) |
| pwos-correct | correct | tier-2-methodology-shim | governance-and-verification | [pwos-correct/SKILL.md](pwos-correct/SKILL.md) |
| pwos-feature-factory | feature-factory | tier-2-methodology-shim | skills-and-packages | [pwos-feature-factory/SKILL.md](pwos-feature-factory/SKILL.md) |
| pwos-cmd | cmd | optional | local-console | [pwos-cmd/SKILL.md](pwos-cmd/SKILL.md) |
| pwos-class-flow | class-flow | optional | development | [pwos-class-flow/SKILL.md](pwos-class-flow/SKILL.md) |
| pwos-isolated-seat-deploy | isolated-seat-deploy | tier-3-high-order-lifecycle | cross-runtime-verification | [pwos-isolated-seat-deploy/SKILL.md](pwos-isolated-seat-deploy/SKILL.md) |
| pwos-learn | learn | tier-2-methodology-shim | learning-and-retirement | [pwos-learn/SKILL.md](pwos-learn/SKILL.md) |
| pwos-pattern-extract | pattern-extract | tier-2-methodology-shim | learning-and-retirement | [pwos-pattern-extract/SKILL.md](pwos-pattern-extract/SKILL.md) |

## Portable Infrastructure Profile

[Architecture and capability map](../docs/architecture/portable-agent-infrastructure.md)
provides a generic LLM-wiki, deterministic navigation, and automatic memory
injection design without an external wiki application or mandatory MCP server.
These are procedures and schema sketches for independent implementations.

## End-to-End Cognitive Pipeline Flow

1. **Initialization, Discovery & Persona Setup**: [pwos-setup](pwos-setup/SKILL.md) -> [pwos-grilling](pwos-grilling/SKILL.md) -> [pwos-quarry](pwos-quarry/SKILL.md) -> [pwos-deconstruct](pwos-deconstruct/SKILL.md) -> [pwos-persona-agent](pwos-persona-agent/SKILL.md)
2. **Adversarial Design Smelting & Harness Audit**: [pwos-crucible](pwos-crucible/SKILL.md) + [pwos-harness-audit](pwos-harness-audit/SKILL.md)
3. **Multi-Persona Orchestration & Compliance-Aware Inter-Runtime Dispatch**: [pwos-wfc](pwos-wfc/SKILL.md) + [pwos-runtime-dispatch](pwos-runtime-dispatch/SKILL.md) ([pwos-deploy-cli](pwos-deploy-cli/SKILL.md)) + [pwos-evidence-gates](pwos-evidence-gates/SKILL.md)
4. **Implementation, Progressive MCP Bridge & Browser VLA**: [pwos-stdd](pwos-stdd/SKILL.md) -> [pwos-tdd](pwos-tdd/SKILL.md) / [pwos-systematic-debugging](pwos-systematic-debugging/SKILL.md) + [pwos-mcp-bridge](pwos-mcp-bridge/SKILL.md) + [pwos-browser-vla](pwos-browser-vla/SKILL.md)
5. **Session Continuity, Terminal Messaging & Round-Trip Verification**: [pwos-session-lifecycle](pwos-session-lifecycle/SKILL.md) + [pwos-terminal-messaging](pwos-terminal-messaging/SKILL.md) + [pwos-rea](pwos-rea/SKILL.md)
6. **Optional Bounded Ambition Brief (explicit invocation only)**: workflow and graph evidence first (see [pwos-deconstruct](pwos-deconstruct/SKILL.md)), then [pwos-ambition](pwos-ambition/SKILL.md), then an independent judge outside the brief; never part of setup or an automatic pipeline.
7. **Optional Skeleton Subsystems (explicit invocation only)**: control plane [pwos-cockpit-cmd](pwos-cockpit-cmd/SKILL.md) + [pwos-hybrid-vla](pwos-hybrid-vla/SKILL.md); plan-only decisions [pwos-decision-cmd](pwos-decision-cmd/SKILL.md); runtime parity [pwos-machine-sync](pwos-machine-sync/SKILL.md); code intelligence [pwos-code-graph](pwos-code-graph/SKILL.md); learning closure [pwos-self-evolution](pwos-self-evolution/SKILL.md); enforcement [pwos-correct](pwos-correct/SKILL.md) + [pwos-feature-factory](pwos-feature-factory/SKILL.md). Method card: [frontier-methods-m1-m11.md](../docs/architecture/frontier-methods-m1-m11.md).
