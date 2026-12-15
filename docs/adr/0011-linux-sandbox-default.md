# 11. Default new Linux runs to bubblewrap

Date: 2026-12-15

## Status

Accepted for local use. Release still requires the full sandboxed evaluation and owner
sign-off from [ADR 0009](0009-bwrap-sandbox.md), plus independent security review.
The [ordinary-coding comparison](../results.md#sandboxed-coding-ladder) covers only a subset.

## Decision

Resolve an omitted `sandbox` to `"bwrap"` on Linux when loading a new configuration or
adding the built-in planner. This covers implementers, reviewers, and planners. Checks and
final grading follow the implementer. Explicit settings win. Other platforms retain the
unsandboxed default.

Resolve the mode before computing the run key and saving the configuration. On Linux,
omission and explicit `"bwrap"` now identify the same run, distinct from an old run with
no saved setting. Resume reads the saved configuration without applying new defaults,
including when starting the remaining steps of an old plan.

If bubblewrap or user namespaces are unavailable, stop with exit 2 rather than silently
reducing isolation. Check availability before starting the implementer and its required
reviewer, before marking a planner started, and before scheduling an evaluation batch.
A trusted agent can explicitly use `sandbox = "none"`; this also removes the filesystem
boundary from its checks.

## Why the guard stays unchanged

The kernel can enforce filesystem restrictions that a command parser cannot. That does
not make read-only files confidential or restrict network access. Hosted models still
need the default `sandbox_network = "shared"`. The [private replay](../results.md#replay-of-a-private-project)
already used sandboxed implementers and recorded 14 network denials and 12 computed
program denials. This decision removes neither check and predicts no reduction in those
denials. A change to network enforcement or guard policy needs a separate decision and
measurement.
