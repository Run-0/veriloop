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
| **GitHub Actions (Zero Secrets)** | `uses: Run-0/veriloop@v0` (or pinned `@v0.1.1`; isolated venv, deterministic check by default + opt-in SARIF upload & AI review) |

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

## GitHub Action Usage

`veriloop` runs inside an isolated virtual environment (`update-environment: false`, `${RUNNER_TEMP}/veriloop-venv`), so it never pollutes your job's `PATH`, Python version, or installed dependencies.

### Minimal Zero-Secret Setup

Runs deterministic guardrails (Gates 1-5) on every pull request with zero API keys or extra secrets:

```yaml
name: Veriloop Guardrails

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read

jobs:
  guardrails:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0 # required for accurate merge-base diff & SEC-1 base policy reading

      - uses: Run-0/veriloop@v0 # or pin exact release: Run-0/veriloop@v0.1.1
        with:
          mode: full
```

### SARIF Code Scanning & Optional Cross-Model AI PR Review

Enable GitHub Code Scanning uploads (`security-events: write`) and/or opt-in cross-model AI PR reviews (`pull-requests: write`):

```yaml
permissions:
  contents: read
  security-events: write # required only when upload-sarif: "true"
  pull-requests: write   # required only when post-pr-comments: "true"

jobs:
  guardrails:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0

      - id: veriloop
        uses: Run-0/veriloop@v0
        with:
          mode: full
          test-cmd: "pytest -q"
          sarif: ".veriloop/reports/guardrail.sarif"
          upload-sarif: "true"
          reviewer-cmd: "codex exec --sandbox read-only -"
          spec: "docs/spec.md"
          post-pr-comments: "true"
          pr-comment-mode: "comment"
          continue-on-guardrail-fail: "false"
```

### Action Inputs

| Input | Default | Description |
| :--- | :--- | :--- |
| `mode` | `"full"` | Guardrail scan mode: `'fast'` (incremental) or `'full'` (full repo scan). |
| `base` | `""` | Base Git ref (defaults to `origin/<pr base_ref>`, or `.veriloop/profile.yaml` `base_branch`). |
| `test-cmd` | `""` | Optional test suite command executed and recorded in `guardrail-latest.json` (default timeout `600s`; override via `VERILOOP_TEST_TIMEOUT`). |
| `sarif` | `".veriloop/reports/guardrail.sarif"` | Output path for the SARIF 2.1.0 report (set `""` to disable). |
| `python-version` | `"3.12"` | Python version used inside veriloop's isolated virtual environment (`update-environment: false`). |
| `reviewer-cmd` | `""` | Optional read-only cross-model CLI command (opt-in AI review; zero secrets needed when omitted). |
| `falsifier-cmd` | `""` | Optional dedicated falsifier CLI command (defaults to `reviewer-cmd`). |
| `spec` | `""` | Optional requirement specification file for `SPEC-3` compliance audit. |
| `post-pr-comments` | `"false"` | Post idempotent PR inline comments when `reviewer-cmd` is enabled (`'true'` or `'false'`). |
| `pr-comment-mode` | `"comment"` | GitHub Review event mode: `'comment'` or `'request-changes'`. |
| `github-token` | `${{ github.token }}` | Token used when `post-pr-comments: "true"`. |
| `upload-sarif` | `"false"` | Upload generated SARIF to GitHub Code Scanning via `github/codeql-action/upload-sarif@v4` (requires `security-events: write`). |
| `continue-on-guardrail-fail` | `"false"` | Run optional AI review even when deterministic guardrails fail (`'true'` or `'false'`). By default, AI review is skipped on guardrail failure to fail fast and save tokens. |

### Action Outputs

| Output | Description |
| :--- | :--- |
| `exit-code` | Exit code returned by `veriloop check` (`'0'` on pass, non-zero on failure). |
| `sarif-path` | Path to the generated SARIF 2.1.0 report (empty if disabled or not written). |
| `report-path` | Path to the generated guardrail JSON report (`.veriloop/reports/guardrail-latest.json`). |

> **Fork PR & Enterprise Security Notice**: The default zero-secret mode (`permissions: contents: read`) is safe to run on `pull_request` events, including untrusted forks. When opting into `reviewer-cmd`, `post-pr-comments: "true"`, or `upload-sarif: "true"`, **never** expose write tokens or LLM API keys to untrusted fork PRs via `pull_request_target`. GitHub Enterprise Server (GHES) is supported automatically via `GITHUB_SERVER_URL` and `GITHUB_API_URL`.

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
