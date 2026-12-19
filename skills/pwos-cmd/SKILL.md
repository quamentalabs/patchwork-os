---
name: pwos-cmd
alias: cmd
description: Bring up the local knowledge map and read-only echo panes, verify a control lease and shut down the owned listener.
category: local-console
tier: optional
---
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Workspace console

## Overview

Use the [bring-up guide](../../docs/bringup/pwos-cmd-bringup.md) for a
private workspace. Run these commands only on explicit request.

## Invariants

Use the configured loopback address and the exact port printed by the
listener. Keep source trees separate from state. A launched pane starts
read-only and accepts only a built-in profile.

## Skeleton Procedure (Ordered Stages)

### 1. Inspect

Run `pwos cmd --config-json config/pwos_cmd.example.json doctor`. Check
the roots and installed assets. A first run can report an absent stamp.

### 2. Initialize

Run `pwos cmd --config-json config/pwos_cmd.example.json init` once.
Investigate any drift before a stopped, explicit restamp.

### 3. Verify

Run `pwos cmd --config-json config/pwos_cmd.example.json smoke`.
Confirm that input without control was refused and the echo came back
over both streaming and polling transports.

### 4. Operate and close

Run `pwos cmd --config-json config/pwos_cmd.example.json serve` in the
foreground. Connect in the browser, inspect the map and launch an echo
pane. Take control for a literal test line. Release it, verify read-only
mode, then reacquire to close. Stop the listener with Ctrl+C.

## Artifacts and Verification Gates

Record only the version, check results and orphan count. Require a verified
stamp, four ready components and a successful smoke receipt with zero orphans.

## Hard Boundaries

Never publish tokens, serve private sources externally, evaluate arbitrary
commands or control unowned processes. Stop on a mismatched deployment.
