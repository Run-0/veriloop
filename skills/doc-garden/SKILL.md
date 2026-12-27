---
name: doc-garden
description: Audit .veriloop rules, AGENTS.md budget, dead file paths, rule conflicts, expired dismissals, and CI promotion candidates via read-only doc-gardener.
---

# Veriloop `doc-garden` — Rule Library Anti-Rot Audit

Periodically (every 10–15 iterations or monthly) audits `AGENTS.md` and `.veriloop/` to keep context lean, accurate, and conflict-free.

## Workflow
1. Launch a read-only subagent using `agents/doc-gardener.md` (or run its 5-point checklist directly for small repositories):
   - **Budget Check**: Verify `AGENTS.md` (`<= 100 lines / <= 4 KB`) and `.veriloop/rules/*.md` (`<= 150 lines / <= 8 KB`).
   - **Dead Path Scan**: Verify every path/glob in `_index.yaml`, `architecture.yaml`, `pitfalls/*.md`, `adr/*.md`, and `dismissed.md` still matches real repository files.
   - **Conflict Check**: Flag contradictory instructions across `AGENTS.md`, `rules/`, `adr/`, and `pitfalls/`.
   - **Promotion Scan**: Highlight active `PIT-*.md` cards with `recurrence_count >= 2` ready for `PROMOTE_TO_CI`.
   - **Expired Dismissals**: Flag entries in `.veriloop/dismissed.md` past their `Expires` date.
2. Present the structured health report and concrete cleanup proposals (`PRUNE`, `FIX_PATH`, `RESOLVE_CONFLICT`, `PROMOTE_TO_CI`, `EXPIRE_DISMISSAL`).
3. Apply ONLY the proposals explicitly approved by the human (following `/evolve` proposal-confirmation discipline).
