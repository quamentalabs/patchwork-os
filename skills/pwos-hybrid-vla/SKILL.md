---
name: pwos-hybrid-vla
alias: hybrid-vla
description: Hybrid DOM plus visual (VLA) control skeleton that acts through structured DOM or loopback HTTP, verifies through the server event stream, and accepts a visual pass only with a structurally valid PNG bound to an independent pixel readback.
category: browser-vla-and-visual-verification
tier: tier-1-visual-gate
paradigms:
  - dom-first-action
  - stream-ground-truth
  - pixel-readback-binding
  - fail-closed-visual-claims
---

# Patchwork-OS Hybrid DOM and Visual Control (pwos-hybrid-vla)

## Overview

This generalized procedure decides how a browser-hosted control surface is driven and verified. Actions go through the structured route (DOM element or loopback HTTP API). Canvas-rendered content such as a terminal is verified through the server event stream, which is the ground truth. A visual claim is accepted only when an independent pixel readback is bound to the exact PNG it describes. The helper lives in `patchwork_os.cockpit_v2_runtime` (`validate_png`, `classify_hybrid_verification`, `handle_key_event`, `split_key_batches`, `sanitize_paste`).

## Invariants

- A DOM PASS is never a visual PASS. A saved screenshot without a readback is recorded as `not_run`, never as a pass.
- A PNG counts only after structural validation: 8-byte magic, CRC32 of every chunk, IHDR first with non-zero width and height, IDAT that inflates, and a final IEND with no trailing bytes.
- A readback is parsed as strict JSON (duplicate keys and non-finite numbers refused), must say `verified: true`, must carry the SHA-256 of the exact PNG (`post_png_sha256` or `image_sha256`), and must name at least the configured number of distinct non-empty anchors (default 2).
- Input is sent in batches of at most the configured byte limit without splitting a character; a carriage return always travels alone, after the text batches have been accepted.
- Pasted text has ESC and CSI bytes stripped and is wrapped in bracketed-paste markers only when the target enabled bracketed paste.
- When the renderer looks frozen or the stream reports backlog overflow, non-idempotent input is never resent blindly: capture the stream first, check whether the command already landed, then reconcile.
- On a lease conflict or a changed pane identity, re-query the identity; never reuse an old identity or lease.

## Skeleton Procedure (Ordered Stages)

### Stage 1: Classify the Target Surface

Decide per element whether it is structured (DOM node, form, API route) or rendered (canvas, video, terminal grid). Structured targets are acted on and checked through the DOM or the API; rendered targets are checked through the server event stream plus pixels.

### Stage 2: Acquire Control and Act Through the Structured Route

Take the single-owner control lease with the current pane identity, send text batches from `split_key_batches`, then send the lone carriage return after a short settle. Record the steer receipt states `queued`, `typed`, `submitted` and `control_released`, and release the lease in a finally block. Record startup keys separately from the prompt and stop when the screen state is unclear.

### Stage 3: Capture Ground Truth

Read the server event stream (snapshot frame first, then live chunks) to confirm what the target actually received. Capture pre-action and post-action DOM digests and PNG screenshots of the visible surface.

### Stage 4: Bind Pixels to an Independent Readback

Have an independent reader (a person or a separate vision pass) inspect the post-action PNG and emit a readback JSON naming the PNG digest and the anchors it saw. Run `classify_hybrid_verification(dom_pass=..., png_bytes=..., readback_json=...)` and keep its `dom`, `visual` and `reasons` fields verbatim in the receipt.

### Stage 5: Report Calibrated Verdicts

Report the DOM verdict and the visual verdict separately. A `not_run` visual verdict names the missing input (no screenshot, no readback). A `fail` names the exact reason code (`PNG_CRC_MISMATCH`, `READBACK_SHA_MISMATCH`, `READBACK_ANCHORS_INSUFFICIENT` and so on).

## Artifacts and Verification Gates

- Steer receipt with the four states and the lease release outcome.
- Verify receipt binding `action_id`, pre and post DOM digests (`sha256:` plus 64 lowercase hex), pre and post PNG paths, and the readback JSON.
- `classify_hybrid_verification` output with `visual: pass` before any claim about rendered layout.
- Parity grid of runtimes by hosts: full parity only when every cell is verified; otherwise list the `not_run` cells explicitly.

## Hard Boundaries

- Never report a visual pass from a DOM check, an intended command, a screenshot path, or a mirror hash.
- Never point the controller at a non-loopback URL (`NON_LOOPBACK_REFUSED`) and never widen the locked authority mode `observe_and_steer_bounded`.
- Launch, steer and end operations are dry-run by default: zero HTTP requests and zero file writes until execution is explicitly requested.
- Never resend non-idempotent input after a timeout or overflow without first checking the stream for the earlier attempt.
