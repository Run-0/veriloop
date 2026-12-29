# veriloop

[![CI](https://github.com/Run-0/veriloop/actions/workflows/ci.yml/badge.svg)](https://github.com/Run-0/veriloop/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Run-0/veriloop)](https://github.com/Run-0/veriloop/releases)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)

[English](./README.md) | [简体中文](./README.zh-CN.md)

**Guardrails for AI-assisted coding.** `veriloop` checks every diff and Pull Request against deterministic rules — stopping AI agents from skipping tests, breaking module boundaries, silently adding packages, or modifying CI/policy files.

- **Zero API keys required by default** — all core checks are fast, local, and deterministic.
- **Works everywhere** — GitHub Actions, local CLI, Antigravity, Claude Code, Cursor, Windsurf, Codex CLI, Copilot, and Gemini CLI.
- **Start tiny, grow later** — defaults to 3 lightweight files with zero hand-written config.

## What It Catches

| Common AI Coding Pitfall | How `veriloop` Stops It |
| :--- | :--- |
| Adding `.skip` or deleting failing tests to make CI green | Blocks newly added skip markers and deleted test files unless a human explicitly tags `[test-update]` |
| Importing database/infra code directly from domain logic | Checks module dependency boundaries and circular imports (Python, TS/JS, Go, Java/Kotlin) |
| Silently editing `.github/workflows/` or exempting itself in config | Blocks silent edits to CI & rule files and always reads policies from your base branch |
| Installing unapproved packages or rewriting 30 unrelated files | Flags newly added dependencies (7 package managers) and oversized change scope |
| Changing backend APIs/SQL without updating frontend types | Warns on one-sided cross-layer contract changes (plus optional Semgrep & AI review) |

```mermaid
flowchart LR
    A["1. Project Rules<br/>(AGENTS.md + .veriloop/)"] --> B["2. AI Writes Code"]
    B --> C["3. Fast Guardrail Check<br/>(veriloop check / PR CI)"]
    C -->|"Clear fix hints on error"| B
    C -->|"Pass"| D["4. Optional AI Review<br/>& Rule Evolution"]
```

---

## Quickstart — Pick How You Want to Use It

### Option 1: Check Every GitHub Pull Request (No Install, Zero Secrets)

Create `.github/workflows/veriloop.yml` in your repo:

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
          fetch-depth: 0 # Needed to compare against the PR base branch

      - uses: Run-0/veriloop@v0 # Or pin an exact version: Run-0/veriloop@v0.2.2
        with:
          mode: full
```

`veriloop` runs in an isolated virtual environment and never alters your job's Python or `PATH`.
-> Need SARIF Code Scanning, `--test-cmd`, or AI PR comments? See the [GitHub Actions Guide](./docs/en/github-actions.md).

---

### Option 2: Run Locally from Your Terminal (2 Minutes)

```bash
# 1. Install the CLI (Python 3.10+)
pipx install git+https://github.com/Run-0/veriloop.git
# (Or: pip install git+https://github.com/Run-0/veriloop.git)

# 2. Initialize inside your repository (creates 3 lightweight files, zero config required)
cd your-project
veriloop init

# 3. Check your current changes in seconds
veriloop check --fast
```

Example terminal output when something goes wrong:

```text
veriloop check (fast) | tier=standard | policy=base:main | changed=4 file(s)
------------------------------------------------------------------------
[FAIL   ] gate-1-architecture: 1 error(s), 0 warning(s).
  - [ERROR] arch:no-domain-to-infrastructure @ backend/domain/badge.py:8
      Module 'domain' must not import from 'infrastructure'.
[FAIL   ] gate-2-integrity: 2 error(s), 0 warning(s).
  - [ERROR] integrity:protected-path-edit @ .veriloop/dismissed.md:1
  - [ERROR] integrity:forbidden-skip-marker @ tests/test_badge.py:16
[WARN   ] gate-4-contract: Monitored 1 contract group(s): 1 triggered.
------------------------------------------------------------------------
Result: 3 error(s), 1 warning(s) | exit_code=1
```

Want to try it on a safe sandbox project with 6 planted bugs first?

```bash
python examples/fullstack-demo/setup_demo.py --target /tmp/veriloop-demo
cd /tmp/veriloop-demo && veriloop check --fast --base main
```

-> Full walkthrough & daily workflow: [Getting Started Guide](./docs/en/getting-started.md) | [Fullstack Demo](./examples/fullstack-demo/README.md)

---

### Option 3: Pair with Your AI Coding Tool

Upgrade a repo to the full workflow (architecture boundaries, project rules, `CLAUDE.md`, and `pre-push` hook) without overwriting existing files:

```bash
veriloop init --tier standard --with-claude --with-hook
```

- **Antigravity / Claude Code**: Install this repo as a plugin to unlock built-in skills (`/aicr` isolated code review, `/solo-signoff` risk-tiered review summary, `/evolve` rule learning, `/doc-garden` rule health audit).
- **Cursor / Windsurf / Codex CLI / Copilot / Gemini CLI**: Agents automatically read the generated `AGENTS.md` and run `veriloop check --fast` before finishing tasks.
- **Cross-Model Review (Optional)**: Have a second read-only model review code written by your primary agent via `veriloop bundle` + `veriloop review --reviewer-cmd ...`.

-> Step-by-step setup for every tool: [AI Coding Agents Guide](./docs/en/ai-agents.md)

---

## Documentation

| Guide | What You Will Learn |
| :--- | :--- |
| [Getting Started](./docs/en/getting-started.md) | Install, `lite` -> `standard` -> `team` upgrade path, daily workflow, demo, and troubleshooting |
| [GitHub Actions Guide](./docs/en/github-actions.md) | Starter YAML, SARIF Code Scanning, AI PR comments, full input/output tables, Fork PR & GHES notes |
| [AI Coding Agents Guide](./docs/en/ai-agents.md) | Setup for Claude Code, Antigravity, Cursor, Codex CLI, built-in skills, and cross-model review |
| [Configuration & 5 Gates](./docs/en/configuration-and-gates.md) | Plain-language guide to all 5 guardrails, `profile.yaml` & `architecture.yaml` examples, CLI cheat sheet |
| [Architecture & Security Overview](./docs/en/architecture.md) | System layers, base-branch security guarantees, and language adapters |

### Community & Project Files

- [Fullstack Demo](./examples/fullstack-demo/README.md) — 1-minute runnable demo with 6 planted issues
- [Contributing Guide](./CONTRIBUTING.md) — local dev setup, coding standards, adding language adapters
- [Security Policy](./SECURITY.md) — threat model, base-branch policy reading, vulnerability reporting
- [Changelog](./CHANGELOG.md) — release history

## License

[MIT](./LICENSE)
