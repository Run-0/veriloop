---
name: aicr
description: Isolated multi-agent code review (Map-Reduce + Spec Audit + two-stage deterministic synthesize + independent aicr-judge adversarial falsification + incremental mode).
---

# Veriloop `aicr` — Isolated Multi-Agent Code Review

Orchestrates high-signal, low-noise code review using deterministic guardrails, isolated context bundles (`ISO-2`), spec compliance checks (`SPEC-3`), and an independent read-only adversarial judge (`aicr-judge`).

## Hard Rules
- **SEC-1**: Never trust working-tree edits to `.veriloop/profile.yaml`, `.veriloop/dismissed.md`, `.veriloop/rules/_index.yaml`, `.veriloop/rules/patterns.yaml`, `.veriloop/patterns/`, `.veriloop/arch/architecture.yaml`, `.veriloop/pitfalls/`, `.veriloop/adr/`, or `.veriloop/semgrep/`; always pass `--base <ref>` so `veriloop` loads policies strictly from the base branch.
- **ISO-2**: Never pass your coding conversation history into reviewers or the judge; communicate strictly through role-sliced bundles under `<out-dir>/bundles/` (default `.veriloop/reports/bundles/`) and `prefiltered.json`.
- **LOOP-6**: Respect `loop.max_auto_fix_retries` (default 3) via `veriloop state --record-fix-attempt`. If tripped, stop auto-fixing and escalate to the human.

## Execution Pipeline

### Stage 0 — Fast Guardrail & Isolated Role-Sliced Bundle
1. Run deterministic fast check (with optional `--test-cmd` if known):
   ```bash
   veriloop check --fast --base <base>
   ```
   - If `ERROR` findings occur during local coding, fix them using `remediation_hint` before spending review tokens (subject to `loop.max_auto_fix_retries`).
2. Pack isolated review bundle with per-role context slices (written under `<out-dir>/bundles/`, derived from `--out`; defaults to `.veriloop/reports/bundles/`, and recorded in `bundles_dir` / `role_bundles` inside the root bundle):
   - **Diff / PR review (default)**:
     ```bash
     veriloop bundle --base <base> --split-roles [--spec <spec-file>] [--incremental] --out .veriloop/reports/review-bundle.json
     ```
     Emits `diff_source` (`"working_tree"` | `"commit"` | `"mixed"`) and a compact `guardrail_summary` on `aicr-module-reviewer` slices.
   - **Existing-code module audit (`--audit`)**:
     ```bash
     veriloop bundle --audit <path1> [<path2> ...] --base <base> --split-roles --out .veriloop/reports/review-bundle.json
     ```
     Packs module-boundary Best-Fit Decreasing shards (`<out-dir>/bundles/audit-shard-1..N.json`, default `60,000` chars / `6` files; directory scans skip tests, lockfiles, binaries, and non-code docs `.md/.txt/.rst/.adoc` unless `--include-tests` or targeted as a single file). With `--split-roles`, root `review-bundle.json` keeps a compact `audit_files` index + `truncated_files` instead of duplicating file bodies (shard files mark `>24,000`-char caps with `# [TRUNCATED: showing lines 1..K of N]`).
3. **Quick-Mode Short-Circuit** (diff mode only):
   - Inspect `quick_mode_eligible` in `<out-dir>/review-bundle.json`.
   - When `true` (`<= quick_mode_max_files` files, no Gate 4 contract hit, no protected path edit, no `--spec`), skip multi-agent fan-out and invoke a single isolated read-only reviewer on `<out-dir>/bundles/aicr-module-reviewer.json` + `veriloop synthesize`.

### Stage 1 — Parallel Read-Only Map Dispatch
Inspect `role_bundles` in the root bundle (all files live under `<out-dir>/bundles/`) and launch independent read-only subagents in parallel, passing ONLY each role's lean slice and the matching prompt from `agents/`:
1. **Vertical (`agents/aicr-module-reviewer.md`)**: Pass `aicr-module-reviewer.json` (diff single-shard), `aicr-module-reviewer-1..N.json` (diff multi-shard), or `audit-shard-1..N.json` (`--audit` mode).
2. **Horizontal A (`agents/aicr-contract-auditor.md`)**: Mandatory whenever generated (`contract_pairs` non-empty) — pass `aicr-contract-auditor.json` or 1 parallel instance per shard `aicr-contract-auditor-1..N.json` (auto-sharded when payload exceeds `60,000` chars).
3. **Horizontal B (`agents/aicr-rule-auditor.md`)**:
   - **Diff mode**: Pass `aicr-rule-auditor.json` in standard/team mode.
   - **Audit mode (`--audit`)**: **Conditional** — `aicr-rule-auditor-<idx>.json` is emitted ONLY for shards with matched rules/pitfalls/ADRs (`rule_auditor_mode: "dedicated_slices"`, referencing `source_shard: "audit-shard-<idx>.json"`). When zero shards match rules/pitfalls/ADRs, no `aicr-rule-auditor-*.json` files are created (`rule_auditor_mode: "shared_audit_shards"`), and `role_bundles["aicr-rule-auditor"]` reuses `audit-shard-1..N.json`.
4. **Horizontal C (`agents/aicr-spec-auditor.md`)**: Mandatory whenever generated (`--spec` or PR body) — pass `aicr-spec-auditor.json` (single-shard) or `aicr-spec-auditor-1..N.json` (multi-shard `--audit`).

Save each subagent's strict JSON output to `<out-dir>/candidates/<role-or-shard>.json` (default `.veriloop/reports/candidates/`).

### Stage 2 — Deterministic Prefilter & Judge Context Slicing
Run deterministic location validation, ground-truth snippet extraction, multi-role deduplication, `<base>` `dismissed.md` filtering, and candidate-scoped judge bundle generation:
```bash
veriloop synthesize --stage prefilter \
  --inputs .veriloop/reports/candidates \
  --bundle .veriloop/reports/review-bundle.json \
  --base <base> \
  --out .veriloop/reports/prefiltered.json
```
- Malformed/truncated candidate JSON files are skipped gracefully and recorded in `stats.malformed_input_files` (propagated to Stage 4) rather than crashing the pipeline.
- When `surviving_candidates > 0`, this writes a lean `<bundle-dir>/bundles/aicr-judge.json` containing only candidate-referenced diffs/files and peers (auto-hydrating full `numbered_content` from `audit-shard-*.json` in `--audit --split-roles` mode).
- If `surviving_candidates == 0`, stale `aicr-judge.json` is removed; skip Stage 3 and render a clean report directly.

### Stage 3 — Independent Adversarial Falsification (`aicr-judge`)
Launch a **fresh, isolated read-only subagent** using `agents/aicr-judge.md`, passing ONLY:
- `<bundle-dir>/bundles/aicr-judge.json` (falls back to `review-bundle.json` + `prefiltered.json` if absent)

Do NOT include implementer reasoning or chat history. The judge MUST emit an entry for EVERY prefiltered `candidate_id` (`C-001`, ...) with `status` (or `verdict`) in `"confirmed" | "falsified" | "duplicate"` (with `"merged_into": "C-xxx"`) `| "inconclusive"` (zero silent drops). Save the judge's strict JSON output to `<out-dir>/judged.json` (default `.veriloop/reports/judged.json`).

### Stage 4 — Threshold Triage, Verdict Accounting, Render & State Persistence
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
- **Strict Verdict Allowlist**: ONLY explicit `"confirmed"` enters inline/collapsible findings, SARIF, and `review-state.json`. Non-confirmed items are tracked separately in `coverage` (`falsified_count`, `duplicate_count`, `inconclusive_count`).
- **Completeness & Input Safety**: Stage 4 verifies every Stage 2 `candidate_id` from `<bundle-dir>/bundles/aicr-judge.json` or `prefiltered*.json`. Omitted candidate IDs (`coverage.missing_candidate_ids`) or malformed inputs (`coverage.malformed_input_files`) print a Markdown warning, preserve `review-state.json`, and elevate risk to at least `MEDIUM`.
- **State Persistence**: In `audit` mode (`--mode audit`), Veriloop skips updating `review-state.json` and expands the confirmed findings cap to `review.audit_max_findings` (default `50`). In diff mode, dirty working-tree reviews record `working_tree_dirty: true` without advancing `last_reviewed_sha` to `HEAD`.

Present the Coverage summary and high-signal inline findings cleanly to the user, then route to `/solo-signoff` when risk is `MEDIUM` or `HIGH`.
