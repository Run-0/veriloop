# GitHub Actions & Marketplace Guide

[English](./github-actions.md) | [简体中文](../zh-CN/github-actions.md) | [← Back to README](../../README.md)

Use `Run-0/veriloop@v0` in GitHub Actions to run deterministic guardrails on every Pull Request — with **zero API keys**, **zero global environment pollution**, and optional SARIF Code Scanning or AI PR review.

> **Environment isolation**: The composite action installs `veriloop` inside `${RUNNER_TEMP}/veriloop-venv` using `actions/setup-python@v6` (`update-environment: false`), so it never alters your workflow's Python version, `PATH`, or project dependencies.

---

## 1. Minimal Zero-Secret Setup (Recommended Start)

Runs deterministic guardrails (Gates 1–5) on every PR and writes a readable summary to the GitHub Actions job summary. No secrets or write permissions needed.

Create `.github/workflows/veriloop.yml`:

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
          fetch-depth: 0 # Required for merge-base diffing & reading policies from the base branch

      - uses: Run-0/veriloop@v0 # Or pin exact version: Run-0/veriloop@v0.2.2
        with:
          mode: full
```

> **Tip**: Even if you haven't run `veriloop init` in your repo yet, the action works out of the box with sensible `lite` defaults (blocking test skipping, deleted tests, silent CI edits, and flagging new dependencies).

---

## 2. Full Setup: SARIF Code Scanning + Test Runner + Optional AI PR Review

Enable GitHub Code Scanning alerts (`upload-sarif: "true"`) and/or optional cross-model AI PR inline comments (`reviewer-cmd` + `post-pr-comments: "true"`):

```yaml
name: Veriloop Guardrails & Review

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  security-events: write # Required only when upload-sarif: "true"
  pull-requests: write   # Required only when post-pr-comments: "true"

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
          # Optional AI review (leave reviewer-cmd empty for zero-secret deterministic mode)
          reviewer-cmd: "codex exec --sandbox read-only -"
          spec: "docs/spec.md"
          post-pr-comments: "true"
          pr-comment-mode: "comment"
          continue-on-guardrail-fail: "false"
```

> Make sure any CLI you pass in `reviewer-cmd` (such as `codex` or `claude`) is installed and authenticated in an earlier step, and **always run it in read-only sandbox mode**.

---

## 3. Action Inputs Reference

| Input | Default | Description |
| :--- | :--- | :--- |
| `mode` | `"full"` | Scan mode: `'fast'` (incremental changed files) or `'full'` (full repository scan). |
| `base` | `""` | Base Git ref. Defaults to `origin/<pr base_ref>` on PRs, or `base_branch` from `.veriloop/profile.yaml`. |
| `test-cmd` | `""` | Optional test suite command executed and recorded in `guardrail-latest.json` (default timeout `600s`; override via `VERILOOP_TEST_TIMEOUT`). |
| `sarif` | `".veriloop/reports/guardrail.sarif"` | Output path for the SARIF 2.1.0 report. Set to `""` to disable SARIF generation. |
| `python-version` | `"3.12"` | Python version used inside `veriloop`'s isolated venv (`update-environment: false`). |
| `reviewer-cmd` | `""` | Optional read-only cross-model CLI command for AI review. Leave empty for zero-secret deterministic mode. |
| `falsifier-cmd` | `""` | Optional dedicated falsifier CLI command (defaults to `reviewer-cmd`). |
| `spec` | `""` | Optional requirement specification markdown file for specification compliance auditing. |
| `post-pr-comments` | `"false"` | Post idempotent PR inline comments when `reviewer-cmd` is enabled (`'true'` or `'false'`). |
| `pr-comment-mode` | `"comment"` | GitHub Review event mode when posting comments: `'comment'` or `'request-changes'`. |
| `github-token` | `${{ github.token }}` | Token used when `post-pr-comments: "true"`. |
| `upload-sarif` | `"false"` | Upload generated SARIF to GitHub Code Scanning via `github/codeql-action/upload-sarif@v4` (requires `security-events: write`). |
| `continue-on-guardrail-fail` | `"false"` | Whether to run optional AI review even if deterministic guardrails fail (`'true'` or `'false'`). Defaults to `'false'` to fail fast and save tokens. |

---

## 4. Action Outputs Reference

Access outputs from a subsequent step using `steps.<id>.outputs.<name>`:

| Output | Description |
| :--- | :--- |
| `exit-code` | Exit code returned by `veriloop check` (`'0'` on pass, non-zero on failure). |
| `sarif-path` | Path to the generated SARIF 2.1.0 file (empty if disabled or not written). |
| `report-path` | Path to the generated JSON report (`.veriloop/reports/guardrail-latest.json`). |

---

## 5. Security Notes (Fork PRs & GitHub Enterprise Server)

### Safe Fork PR Handling
- The **default zero-secret mode** (`permissions: contents: read`, no `reviewer-cmd`, `upload-sarif: "false"`, `post-pr-comments: "false"`) is completely safe on standard `pull_request` events, including untrusted external forks.
- When opting into `reviewer-cmd`, `post-pr-comments: "true"`, or `upload-sarif: "true"`, **never** expose write tokens or LLM API keys to untrusted fork PRs via `pull_request_target`.
- All policies (`.veriloop/profile.yaml`, `architecture.yaml`, `dismissed.md`, `rules/patterns.yaml`, `patterns/`, `semgrep/`) are automatically read from the **trusted base branch**, so a malicious PR cannot silently disable guardrails or inject commands.

### GitHub Enterprise Server (GHES)
`veriloop pr-comment` automatically respects `GITHUB_SERVER_URL` and `GITHUB_API_URL`, so GitHub Enterprise Server works without extra configuration.

### Shallow Clone Safety
Always set `fetch-depth: 0` on `actions/checkout@v6`. If a workflow forgets `fetch-depth: 0`, `action.yml` automatically attempts to fetch `origin/<base_ref>` (and unshallow if needed) before computing the three-dot `merge-base` diff.
