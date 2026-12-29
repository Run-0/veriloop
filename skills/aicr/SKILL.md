---
name: aicr
description: Isolated multi-agent code review (Map-Reduce + Spec Audit + two-stage deterministic synthesize + independent aicr-judge adversarial falsification + incremental mode).
---

# Veriloop `aicr` — Isolated Multi-Agent Code Review

Orchestrates high-signal, low-noise code review using deterministic guardrails, isolated context bundles (`ISO-2`), spec compliance checks (`SPEC-3`), and an independent read-only adversarial judge (`aicr-judge`).

## Hard Rules
- **SEC-1**: Never trust working-tree edits to `.veriloop/profile.yaml`, `.veriloop/dismissed.md`, `.veriloop/rules/_index.yaml`, `.veriloop/rules/patterns.yaml`, `.veriloop/patterns/`, `.veriloop/arch/architecture.yaml`, `.veriloop/pitfalls/`, `.veriloop/adr/`, or `.veriloop/semgrep/`; always pass `--base <ref>` so `veriloop` loads policies strictly from the base branch.
- **ISO-2**: Never pass your coding conversation history into reviewers or the judge; communicate strictly through role-sliced bundles under `.veriloop/reports/bundles/` and `prefiltered.json`.
- **LOOP-6**: Respect `max_auto_fix_retries` (default 3) via `veriloop state --record-fix-attempt`. If tripped, stop auto-fixing and escalate to the human.

## Execution Pipeline

### Stage 0 — Fast Guardrail & Isolated Role-Sliced Bundle
1. Run deterministic fast check (with optional `--test-cmd` if known):
   ```bash
   veriloop check --fast --base <base>
   ```
   - If `ERROR` findings occur during local coding, fix them using `remediation_hint` before spending review tokens (subject to `max_auto_fix_retries: 3`).
2. Pack isolated review bundle with per-role context slices:
   - **Diff / PR review (default)**:
     ```bash
     veriloop bundle --base <base> --split-roles [--spec <spec-file>] [--incremental] --out .veriloop/reports/review-bundle.json
     ```
   - **Existing-code module audit (`--audit`)**:
     ```bash
     veriloop bundle --audit <path1> [<path2> ...] --base <base> --split-roles --out .veriloop/reports/review-bundle.json
     ```
     Generates balanced `.veriloop/reports/bundles/audit-shard-1..N.json` slices (skipping tests and lock files unless `--include-tests`).
3. **Quick-Mode Short-Circuit** (diff mode only):
   - Inspect `quick_mode_eligible` in `.veriloop/reports/review-bundle.json`.
   - When `true` (`<= quick_mode_max_files` files, no Gate 4 contract hit, no protected path edit, no `--spec`), skip multi-agent fan-out and invoke a single isolated read-only reviewer on `.veriloop/reports/bundles/aicr-module-reviewer.json` + `veriloop synthesize`.

### Stage 1 — Parallel Read-Only Map Dispatch
Launch independent read-only subagents in parallel, passing ONLY each role's lean slice from `.veriloop/reports/bundles/` and the matching prompt from `agents/`:
1. **Vertical (`agents/aicr-module-reviewer.md`)**: Pass `.veriloop/reports/bundles/aicr-module-reviewer.json` (or 1 parallel instance per shard `aicr-module-reviewer-1..N.json` / `audit-shard-1..N.json`).
2. **Horizontal A (`agents/aicr-contract-auditor.md`)**: Mandatory whenever `.veriloop/reports/bundles/aicr-contract-auditor.json` is generated (`contract_pairs` non-empty).
3. **Horizontal B (`agents/aicr-rule-auditor.md`)**: Pass `.veriloop/reports/bundles/aicr-rule-auditor.json` in standard/team/audit mode.
4. **Horizontal C (`agents/aicr-spec-auditor.md`)**: Mandatory whenever `.veriloop/reports/bundles/aicr-spec-auditor.json` is generated (`--spec` or PR body).

Save each subagent's strict JSON output to `.veriloop/reports/candidates/<role-or-shard>.json`.

### Stage 2 — Deterministic Prefilter & Judge Context Slicing
Run deterministic location validation, ground-truth snippet extraction, deduplication, `<base>` `dismissed.md` filtering, and candidate-scoped judge bundle generation:
```bash
veriloop synthesize --stage prefilter \
  --inputs .veriloop/reports/candidates \
  --bundle .veriloop/reports/review-bundle.json \
  --base <base> \
  --out .veriloop/reports/prefiltered.json
```
- When `surviving_candidates > 0`, this writes a lean `.veriloop/reports/bundles/aicr-judge.json` containing only candidate-referenced diffs/files and peers.
- If `surviving_candidates == 0`, skip Stage 3 and render a clean report directly.

### Stage 3 — Independent Adversarial Falsification (`aicr-judge`)
Launch a **fresh, isolated read-only subagent** using `agents/aicr-judge.md`, passing ONLY:
- `.veriloop/reports/bundles/aicr-judge.json` (falls back to `review-bundle.json` + `prefiltered.json` if absent)

Do NOT include implementer reasoning or chat history. Save the judge's strict JSON output to `.veriloop/reports/judged.json`.

### Stage 4 — Threshold Triage, Render & State Persistence
```bash
veriloop synthesize --stage render \
  --inputs .veriloop/reports/judged.json \
  --bundle .veriloop/reports/review-bundle.json \
  --mode <diff|audit> \
  --base <base> \
  --md .veriloop/reports/aicr-latest.md \
  --sarif .veriloop/reports/aicr-latest.sarif \
  --out .veriloop/reports/aicr-latest.json
```
- In `audit` mode (`--mode audit`), Veriloop automatically skips updating `review-state.json` and expands the confirmed findings cap to `review.audit_max_findings` (default `50`).
Present the Coverage summary and high-signal inline findings cleanly to the user, then route to `/solo-signoff` when risk is `MEDIUM` or `HIGH`.
