---
name: solo-signoff
description: Risk-tiered human sign-off brief aggregating guardrail and aicr reports with 4 decisive actions (Fix, Dismiss, Accept Evolution, Promote to CI) and auto-fix circuit breaker.
---

# Veriloop `solo-signoff` — Risk-Tiered Sign-off & Closed Loop

Aggregates `.veriloop/reports/guardrail-latest.json` and `.veriloop/reports/aicr-latest.json` into a single-screen decision brief so low-risk changes pass silently and medium/high-risk changes get crisp human verdicts.

## Risk Classification
- **LOW (Auto-Pass)**: Guardrail has `0 ERROR` and `0 WARNING`, AND `aicr` has `0` P0/P1 inline comments and `0` policy modifications. Print a 3-line green summary and finish without interrupting.
- **MEDIUM (Quick Review)**: `0 ERROR`, but guardrail has `WARNING`s (scope/new deps/contract drift) or `aicr` has P2 inline comments or medium-confidence collapsible items.
- **HIGH (Mandatory Sign-off)**: Any guardrail `ERROR`, protected-path/policy modification, or confirmed `P0`/`P1` finding from `aicr`.

## Sign-off Brief Format (One Screen)
1. **Change Profile**: files changed, lines `+A/-D`, policy source (`base:<ref>`), guardrail summary, `aicr` coverage (inline / collapsible / falsified / policy-filtered).
2. **Numbered Verdict Queue**: Every actionable item numbered (`1`, `2`, `3`...) with source (`[aicr | P1 | 95%]` or `[Gate-4 | WARN]`), `file:line`, and 1-line impact.
3. Invite batch replies (e.g. `1 fix+evolve, 2 dismiss, 3 accept`).

## Verdict Actions & Closed-Loop Routing
- **`Fix`**:
  1. First run `veriloop state --record-fix-attempt`. If exit code is `2` (`circuit_breaker_tripped`), STOP automated fixing and hand control to the human (`LOOP-6`).
  2. Apply the minimal code fix, re-run `veriloop check --fast` and project tests, then run incremental `/aicr --incremental` to confirm resolution.
  3. Ask whether to invoke `/evolve` to capture the root cause as a `PIT-xxxx` or contract rule.
- **`Dismiss`**:
  - Draft a structured `DISM-xxxx` entry for `.veriloop/dismissed.md` (Scope, Category, Reason, Expires) and wait for human confirmation before writing. Remind the user that committing `.veriloop/dismissed.md` requires `[arch-change]` in the commit message (`SEC-1`).
- **`Accept Evolution`**:
  - Draft updates to `.veriloop/arch/architecture.yaml`, `.veriloop/rules/cross-layer-contracts.md`, or a new `ADR-xxxx.md` via `/evolve` proposal confirmation.
- **`Promote to CI`**:
  - Hand off to `/evolve` (`PROMOTE_TO_CI`) to draft a deterministic `.veriloop/rules/patterns.yaml` / `.veriloop/patterns/<rule>.yaml` or `architecture.yaml` constraint (or `.veriloop/semgrep/<rule>.yaml` for deep AST/taint rules) and mark the source pitfall `promoted_to_ci`.
