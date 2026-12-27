# Changelog

All notable changes to `veriloop` are documented in this file.

## [0.1.0] - 2026-12-27

### Added
- **Tool-Agnostic Core CLI (`veriloop`)**:
  - `veriloop init` with 3 progressive tiers (`lite` / `standard` / `team`), language stack auto-detection, non-destructive in-place upgrades, `--with-claude`, `--with-hook`, and `--with-ci`.
  - `veriloop check` implementing 5-gate deterministic guardrails (Gate 1 architecture boundaries & cycles, Gate 2 `SEC-1` protected paths & `RUN-4` smart test integrity, Gate 3 blast radius + 7-manifest new dependencies + formatting noise, Gate 4 cross-layer contract drift, Gate 5 Semgrep custom rules with graceful degradation), optional `--test-cmd`, JSON & SARIF 2.1.0 outputs.
  - Pluggable `LanguageAdapter` registry with built-in `python_ast`, `js_ts` (`dependency-cruiser` bridge + `tsconfig.json` fallback), `go_list` (`go list -json ./...`), and `java_kotlin` (+ ArchUnit JVM integration guide).
  - `veriloop bundle` isolated review context packer with base-branch policy reading, cross-layer peer file embedding, `--spec` loading (`SPEC-3`), and `--incremental` range calculation (`LOOP-6`).
  - Two-stage `veriloop synthesize` (`--stage prefilter` for deterministic file/line validation, dedupe, and base `dismissed.md` filtering; `--stage render` for hard confidence thresholds, Top-10 budget, Markdown/SARIF output, and `review-state.json` reconciliation).
  - `veriloop review` cross-model read-only CLI orchestrator (`--reviewer-cmd` / `--falsifier-cmd`) with JSON extraction and retry tolerance.
  - `veriloop pr-comment` idempotent GitHub PR publisher with diff-hunk validation (promotes out-of-diff findings to summary body to prevent HTTP 422).
  - `veriloop state` managing `.veriloop/reports/review-state.json` and `max_auto_fix_retries: 3` circuit breaker.
  - Ultra-fast pure-stdlib `veriloop hook session-start` & `pre-tool-use` handlers matching Antigravity camelCase protojson.
- **Multi-Host Plugin Assets**:
  - Root `plugin.json`, `hooks.json`, `rules/AGENTS.md` (`<= 80 lines / <= 4 KB`), `.claude-plugin/plugin.json`, 5 open `skills/*/SKILL.md`, and 6 read-only `agents/*.md` prompts (including `aicr-spec-auditor` and isolated `aicr-judge`).
- **CI & Demo**:
  - Zero-secret composite `action.yml` and repository dogfooding `.github/workflows/ci.yml`.
  - `examples/fullstack-demo/` fixture and `setup_demo.py` generator exercising 6 planted real-world scenarios.
