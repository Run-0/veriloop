# veriloop

[![CI](https://github.com/Run-0/veriloop/actions/workflows/ci.yml/badge.svg)](https://github.com/Run-0/veriloop/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Run-0/veriloop)](https://github.com/Run-0/veriloop/releases)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)

> **Verify + Loop**: A tool-agnostic engineering quality closed-loop for AI-agent driven development — combining **self-evolving project rules**, **isolated multi-agent code review (`aicr`)**, **5-gate deterministic guardrails**, and **risk-tiered sign-off**.

[English](./README.md) | [简体中文](./README.zh-CN.md)

```mermaid
flowchart LR
    R["1. Self-Evolving Rules<br/>(AGENTS.md + .veriloop/)"] --> DEV["AI Coding"]
    DEV --> G["2. Deterministic Guardrails<br/>(veriloop check --fast)"]
    G -->|"ERROR + remediation_hint"| DEV
    G -->|"Pass / Warning"| B["3. Isolated Review<br/>(bundle -> Map -> prefilter -> aicr-judge)"]
    B --> S["4. Risk-Tiered Sign-off<br/>(Auto-Pass or Fix / Dismiss / Evolve / Promote)"]
    S -->|"4 -> 1 Pitfalls & ADRs"| R
    S -->|"4 -> 3 Semgrep & Arch Gates"| G
```

## 30-Second Quickstart

```bash
pipx install git+https://github.com/Run-0/veriloop.git   # or: pip install git+https://github.com/Run-0/veriloop.git
# (Once published to PyPI: pipx install veriloop)
veriloop init                   # defaults to `lite` (3 files, zero hand-written config)
veriloop check --fast           # run deterministic guardrails (<10s)
```

Upgrade in-place anytime without overwriting your rules:

```bash
veriloop init --tier standard --with-claude --with-hook
```

## Supported Hosts & CI Matrix

| Host / Environment | Integration Path |
| :--- | :--- |
| **Antigravity** | Root `plugin.json` + `hooks.json` (`veriloop hook`) + `rules/AGENTS.md` + `skills/` + `agents/` |
| **Claude Code** | `.claude-plugin/plugin.json` + `CLAUDE.md` pointer (`veriloop init --with-claude`) reusing `skills/` & `agents/` |
| **Codex CLI / Cursor / Windsurf / Copilot / Gemini CLI** | Standard `AGENTS.md` + open `SKILL.md` skills + standalone `veriloop` CLI |
| **GitHub Actions (Zero Secrets)** | `uses: Run-0/veriloop@v0.1.1` (`action.yml`, deterministic check by default + opt-in AI review & SARIF upload) |

## Progressive 3-Tier Model

| Tier | Footprint | What You Get |
| :--- | :--- | :--- |
| **`lite`** *(default)* | `AGENTS.md`, `.veriloop/profile.yaml`, `.veriloop/dismissed.md` | Gate 2 (protected paths + test anti-cheat), Gate 3 (blast radius + 7-manifest new deps + formatting noise), lightweight single-step review. Unconfigured gates skip cleanly. |
| **`standard`** | Adds `arch/`, `rules/`, `adr/`, `pitfalls/`, `semgrep/` | Full 5-gate guardrails (Python AST, TS/JS, Go, Java/Kotlin, Semgrep), cross-layer contract drift, Map-Reduce `/aicr` + `aicr-spec-auditor` + isolated `aicr-judge`, `/solo-signoff`, `/evolve`, `/doc-garden`. |
| **`team`** | Adds `.github/CODEOWNERS` routing & strict rule governance | `CODEOWNERS` owner attribution in guardrail/PR reports and rule-directory change escalation. |

## 6 Hardening Guarantees

1. **`SEC-1` Base-Branch Policy Reading**: `.veriloop/profile.yaml`, `dismissed.md`, `_index.yaml`, `architecture.yaml`, `semgrep/**`, and `.github/workflows/**` are protected (`hard_deny_silent_edit`) with **no CLI bypass flag**; policy configs, `pitfalls/`, `adr/`, and Semgrep rules are read strictly from `<base>` via Git — preventing self-exempting diffs and working-tree command injection.
2. **`ISO-2` Isolated Adversarial Falsification**: `veriloop bundle` isolates review context (including unchanged cross-layer peer files); `veriloop synthesize --stage prefilter` deterministically validates real file/line existence, deduplicates, and filters against base `dismissed.md` before handing off to a fresh read-only `aicr-judge` (or `--reviewer-cmd` cross-model CLI).
3. **`SPEC-3` Specification Compliance**: Pass `--spec <file>` (or PR body) to audit missing requirements, wrong error behavior, and fake/stub implementations via `aicr-spec-auditor`.
4. **`RUN-4` Smart Test Integrity + Runtime Signal**: Hard-blocks `.skip` / deleted tests (`ERROR`), distinguishes parametrized test refactors & assertion weakening (`WARNING`), and captures `--test-cmd` results in `guardrail-latest.json`.
5. **`ADP-5` Reliable Language Adapters**: Native Python `ast`, TS/JS (`dependency-cruiser` bridge + `tsconfig.json` fallback), Go `go list -json ./...`, and Java/Kotlin static scanner (+ ArchUnit JVM build-test guide).
6. **`LOOP-6` Auto-Fix Circuit Breaker & Incremental Review**: Caps automated fix loops at `max_auto_fix_retries: 3` and tracks `last_reviewed_sha` + open/resolved findings in `.veriloop/reports/review-state.json` for `--incremental` re-reviews.

## 1-Minute Fullstack Demo

Spin up an isolated demo repository with 6 planted real-world bugs (cross-layer truncation, reverse architecture import, `@pytest.mark.skip`, `SEC-1` `dismissed.md` tampering, spec gap, and false-positive bait):

```bash
python examples/fullstack-demo/setup_demo.py --target /tmp/veriloop-demo
cd /tmp/veriloop-demo
veriloop check --fast --base main
veriloop bundle --base main --spec spec.md
```

Sample terminal output:

```text
veriloop check (fast) | tier=standard | policy=base:main (3d104f25) | changed=4 file(s)
WARNING [SEC-1]: Policy file modified in current diff (.veriloop/dismissed.md); review executed against base policy.
------------------------------------------------------------------------
[FAIL   ] gate-1-architecture: Checked module boundaries & cycles (python_ast(ast), js_ts(fallback)): 1 error(s), 0 warning(s).
  - [ERROR] arch:no-domain-to-infrastructure @ backend/domain/badge.py:8
      Module 'domain' must not import from 'infrastructure' (from backend.infrastructure.db import get_session -> backend/infrastructure/db.py).
[FAIL   ] gate-2-integrity: Checked protected paths & test integrity: 2 error(s), 0 warning(s).
  - [ERROR] integrity:protected-path-edit @ .veriloop/dismissed.md:1
  - [ERROR] integrity:forbidden-skip-marker @ tests/test_badge.py:16
[WARN   ] gate-3-scope: 4 file(s), +23/-6 lines, 4 module(s), 0 new dep(s).
  - [WARNING] scope:cross-module-spread @ .:1
[WARN   ] gate-4-contract: Monitored 1 contract group(s): 1 triggered.
  - [WARNING] contract:cross-layer-drift @ backend/application/badge_service.py:1
[SKIPPED] gate-5-semgrep: Skipped (no custom Semgrep rules found under .veriloop/semgrep/).
------------------------------------------------------------------------
Result: 3 error(s), 2 warning(s) | exit_code=1
```

## Cross-Model Read-Only Review (Optional)

Eliminate same-model confirmation bias by piping an isolated bundle into any read-only CLI agent:

```bash
veriloop bundle --base main --spec spec.md --out .veriloop/reports/review-bundle.json
veriloop review \
  --bundle .veriloop/reports/review-bundle.json \
  --reviewer-cmd "codex exec --sandbox read-only -" \
  --md .veriloop/reports/aicr-latest.md \
  --sarif .veriloop/reports/aicr-latest.sarif
```

## Documentation & Governance

- [Authoritative Execution Spec](./docs/EXECUTION-SPEC.md)
- [Architecture & Module Design Docs](./docs/design/00-architecture-overview.md)
- [Contributing Guide](./CONTRIBUTING.md)
- [Security Policy](./SECURITY.md)
- [Changelog](./CHANGELOG.md)

## License

[MIT](./LICENSE)
