---
name: bootstrap
description: Initialize or non-destructively upgrade veriloop in any repository (supports lite, standard, and team tiers, stack auto-detection, CLAUDE.md pointer, and pre-push hook).
---

# Veriloop Bootstrap Skill

Use this skill to set up `veriloop` in a new or existing repository, or to upgrade an existing `lite` setup to `standard` or `team` without overwriting user-edited rules.

## Workflow
1. **Determine Target Tier**:
   - Default to `lite` for fast 30-second onboarding (`AGENTS.md` + `.veriloop/profile.yaml` + `.veriloop/dismissed.md`).
   - Use `standard` when the user wants full architecture boundaries, cross-layer contracts, multi-agent `/aicr`, `/solo-signoff`, and `/evolve`.
   - Use `team` when `CODEOWNERS` routing and strict rule-directory PR governance are needed.
2. **Run CLI Scaffold**:
   ```bash
   veriloop init --tier <lite|standard|team> [--with-claude] [--with-hook] [--with-ci]
   ```
3. **Customize Scoped Config (Standard/Team Only)**:
   - Inspect top-level repository directories and language stacks reported by `veriloop init`.
   - Propose concrete module paths (`modules[]`) and `contract_groups[]` in `.veriloop/arch/architecture.yaml` matching the actual project layout, and confirm with the user before writing changes.
   - Keep root `AGENTS.md` strictly `<= 100 lines` and `<= 4 KB`.
4. **Verify Baseline**:
   - Run `veriloop check --fast` and verify 0 unexpected `ERROR` findings.
   - Remind the user that `.veriloop/reports/` is gitignored and policy edits (`profile.yaml`, `architecture.yaml`, `dismissed.md`, `_index.yaml`, `rules/patterns.yaml`, `patterns/`, `semgrep/`) require `[arch-change]` or `[guardrail-update]` in commit messages once committed.
