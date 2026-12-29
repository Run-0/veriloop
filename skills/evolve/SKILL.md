---
name: evolve
description: Proposal-confirmed knowledge evolution (4->1 and 4->3) to add, merge, supersede, prune, or promote pitfalls/ADRs/rules into deterministic CI guardrails.
---

# Veriloop `evolve` — Proposal-Confirmed Rule Evolution

Turns bug fixes, sign-off verdicts, and architecture decisions into compounding repository memory — strictly via **Propose Diff -> Human Confirm -> Write & Reindex**.

## Never Silent-Write Rule
NEVER modify `.veriloop/profile.yaml`, `.veriloop/rules/`, `.veriloop/patterns/`, `.veriloop/arch/`, `.veriloop/adr/`, `.veriloop/pitfalls/`, `.veriloop/semgrep/`, or `.veriloop/dismissed.md` without first showing the exact proposed action and file diff to the human and receiving explicit approval.

## 5 Supported Atomic Evolution Actions
1. **`ADD`**: Create a new structured card (`PIT-xxxx-<slug>.md`, `ADR-xxxx-<slug>.md`, scoped rule, or `DISM-xxxx` entry).
2. **`MERGE`**: Before creating a new `PIT`, scan existing `.veriloop/pitfalls/PIT-*.md`. If a similar root cause already exists, **merge into it and increment `recurrence_count += 1`** instead of duplicating.
3. **`PROMOTE_TO_CI` (`4 -> 3`)**:
   - Trigger automatically whenever `recurrence_count >= 2` OR the rule is 100% mechanically expressible via pattern rules or import boundaries.
   - Prefer drafting a cross-platform zero-dependency rule under `.veriloop/rules/patterns.yaml` or `.veriloop/patterns/<topic>.yaml` (or an `architecture.yaml` module/ratchet/append-only rule); use `.veriloop/semgrep/<rule-id>.yaml` only when deep AST or data-flow matching is required. Validate locally with `veriloop rules-check` before proposing the commit.
   - Once confirmed and written, update the source `PIT-xxxx.md` frontmatter to `status: promoted_to_ci` and `promoted_rule_id: <id>`, trimming prose to a compact pointer to save context tokens.
4. **`SUPERSEDE / PRUNE`**: When a new ADR replaces an older decision, mark the old ADR `status: superseded` (`superseded_by: ADR-xxxx`) and remove stale red lines from `AGENTS.md`.
5. **`REINDEX`**: Update `.veriloop/rules/_index.yaml` routing globs and ensure root `AGENTS.md` stays `<= 100 lines / <= 4 KB`.

## Scope Check (Project vs Global)
- Project-specific schemas, domains, and ADRs belong strictly in `<project>/.veriloop/`.
- Cross-project universal engineering rules belong in the upstream `veriloop` plugin `rules/AGENTS.md` (propose separately; never bloat it beyond 80 lines / 4 KB).

## Commit Guidance (`SEC-1`)
When approved changes touch protected policy files (`profile.yaml`, `architecture.yaml`, `dismissed.md`, `_index.yaml`, `rules/patterns.yaml`, `patterns/`, `semgrep/`), remind the user to include `[arch-change]` or `[guardrail-update]` in their commit message so `pre-push` and CI recognize the human-approved update.
