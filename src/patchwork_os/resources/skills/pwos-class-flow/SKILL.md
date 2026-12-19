---
name: pwos-class-flow
alias: class-flow
description: Build a typed local workflow, publish detached state and verify explicit file handoffs with the standard library.
category: development
tier: optional
---
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Typed class flow

## Overview

Use this procedure when adding a pipeline or service to a Python project.
Start with the [engine guide](../../docs/architecture/python-class-flow-engine.md).

## Invariants

One runtime owns each registry. One thread publishes state. Successful local
lookups return the original object and record the consumer. Only an explicit
codec moves values across processes.

## Skeleton Procedure (Ordered Stages)

### 1. Name the participants

Assign a unique name to every component and step. Put configuration through
the locked resolver and pass the result to each component. Register cleanup
at acquisition and test a failure halfway through startup.

### 2. Define the handoff

Write the domain type first. Seed a fresh FlowContext with a producer and
read it through the consuming actor with require_obj. Verify identity and
the errors for missing and incorrectly typed bindings.

### 3. Run the plan

Declare dependencies before execution. Return one StepResult per step.
Use immutable parallel inputs, distinct output keys and a separate join.
Choose whether independent steps should continue after failure.

### 4. Publish and inspect

Publish detached JSON values through SharedStateStore. Check timeline order,
lineage and publication after a failed branch. For a file transfer, register
a versioned codec on both sides and verify a separately supplied digest.

## Artifacts and Verification Gates

Run the four scripts under `examples/class_flow/` in a checkout with the
package installed. Require zero exits and inspect their receipts. Example
three intentionally reports a partial flow. Check that closed logs can be
renamed and a modified envelope fails verification.

## Hard Boundaries

Keep mutable domain objects local to one writer. Never decode arbitrary
executable objects, expose terminal data in logs or start workers on import.
