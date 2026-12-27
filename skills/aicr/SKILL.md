---
name: aicr
description: Isolated multi-agent code review (Map-Reduce + Spec Audit + two-stage deterministic synthesize + independent aicr-judge adversarial falsification + incremental mode).
---

# Veriloop `aicr` — Isolated Multi-Agent Code Review

Orchestrates high-signal, low-noise code review using deterministic guardrails, isolated context bundles (`ISO-2`), spec compliance checks (`SPEC-3`), and an independent read-only adversarial judge (`aicr-judge`).

## Hard Rules
- **SEC-1**: Never trust working-tree edits to `.veriloop/profile.yaml`, `.veriloop/dismissed.md`, `.veriloop/rules/_index.yaml`, `.veriloop/arch/architecture.yaml`, `.veriloop/pitfalls/`, `.veriloop/adr/`, or `.veriloop/semgrep/`; always pass `--base <ref>` so `veriloop` loads policies strictly from the base branch.
- **ISO-2**: Never pass your coding conversation history into reviewers or the judge; communicate strictly through `review-bundle.json` and `prefiltered.json`.
- **LOOP-6**: Respect `max_auto_fix_retries` (default 3) via `veriloop state --record-fix-attempt`. If tripped, stop auto-fixing and escalate to the human.

## Execution Pipeline

### Stage 0 — Fast Guardrail & Isolated Bundle
1. Run deterministic fast check (with optional `--test-cmd` if known):
   ```bash
   veriloop check --fast --base <base>
   ```
   - If `ERROR` findings occur during local coding, fix them using `remediation_hint` before spending review tokens (subject to `max_auto_fix_retries: 3`).
2. Pack isolated review bundle:
   ```bash
   veriloop bundle --base <base> [--spec <spec-file>] [--incremental] --out .veriloop/reports/review-bundle.json
   ```
3. **Quick-Mode Short-Circuit**:
   - Inspect `quick_mode_eligible` in `.veriloop/reports/review-bundle.json`.
   - When `true` (`<= quick_mode_max_files` files, no Gate 4 contract hit, no protected path edit, no `--spec`), skip multi-agent fan-out and invoke a single isolated read-only reviewer + `veriloop synthesize` pipeline.

### Stage 1 — Parallel Read-Only Map Dispatch
Launch independent read-only subagents in parallel, passing ONLY `.veriloop/reports/review-bundle.json` and each role prompt from `agents/`:
1. **Vertical (`agents/aicr-module-reviewer.md`)**: 1 instance for `<= 8` files, or 2–5 module-partitioned instances for larger diffs.
2. **Horizontal A (`agents/aicr-contract-auditor.md`)**: Mandatory whenever `contract_pairs` is non-empty or changes touch 2+ layers/schemas/SQL/DTOs.
3. **Horizontal B (`agents/aicr-rule-auditor.md`)**: Always run in standard/team mode.
4. **Horizontal C (`agents/aicr-spec-auditor.md`)**: Mandatory whenever `bundle.spec.content` is non-empty (`--spec` or PR body).

Save each subagent's strict JSON output to `.veriloop/reports/candidates/<role>.json`.

### Stage 2 — Deterministic Prefilter
Run deterministic location validation, ground-truth snippet extraction, deduplication, and `<base>` `dismissed.md` filtering:
```bash
veriloop synthesize --stage prefilter --inputs .veriloop/reports/candidates --base <base> --out .veriloop/reports/prefiltered.json
```
- If `surviving_candidates == 0`, skip Stage 3 and render a clean report directly.

### Stage 3 — Independent Adversarial Falsification (`aicr-judge`)
Launch a **fresh, isolated read-only subagent** using `agents/aicr-judge.md`, passing ONLY:
- `.veriloop/reports/review-bundle.json`
- `.veriloop/reports/prefiltered.json`

Do NOT include implementer reasoning or chat history. Save the judge's strict JSON output to `.veriloop/reports/judged.json`.

### Stage 4 — Threshold Triage, Render & State Persistence
```bash
veriloop synthesize --stage render \
  --inputs .veriloop/reports/judged.json \
  --base <base> \
  --md .veriloop/reports/aicr-latest.md \
  --sarif .veriloop/reports/aicr-latest.sarif \
  --out .veriloop/reports/aicr-latest.json
```
Present the Coverage summary and high-signal inline findings cleanly to the user, then route to `/solo-signoff` when risk is `MEDIUM` or `HIGH`.
