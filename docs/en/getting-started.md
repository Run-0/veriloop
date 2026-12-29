# Getting Started & Daily Workflow

[English](./getting-started.md) | [简体中文](../zh-CN/getting-started.md) | [← Back to README](../../README.md)

This guide walks you from zero to running `veriloop` locally in 5 minutes, explains how the 3 complexity tiers grow with your project, and covers common troubleshooting questions.

---

## 1. Install `veriloop`

Requirements: **Python 3.10+** and **Git** (works on macOS, Linux, and Windows).

```bash
# Recommended: isolated global CLI install via pipx
pipx install git+https://github.com/Run-0/veriloop.git

# Alternative: pip install into your current environment
pip install git+https://github.com/Run-0/veriloop.git
```

Verify installation:

```bash
veriloop --version
```

> Only want PR checks in GitHub Actions without installing anything locally? Jump straight to the [GitHub Actions Guide](./github-actions.md).

---

## 2. Initialize Your Project (`veriloop init`)

Run inside your Git repository root:

```bash
cd your-project
veriloop init
```

By default, `veriloop init` uses the **`lite`** tier — it creates just **3 lightweight files** and requires zero manual configuration:

- `AGENTS.md` — short instructions telling AI coding tools how to work in your repo
- `.veriloop/profile.yaml` — tier, base branch, and optional review settings
- `.veriloop/dismissed.md` — ledger of confirmed false positives (so you never get nagged twice)

### Growing Into `standard` and `team` Tiers

You can upgrade in-place at any time. **`veriloop init` never overwrites files you already edited** (unless you explicitly pass `--force`).

| Tier | Command | What Gets Added | Best For |
| :--- | :--- | :--- | :--- |
| **`lite`** *(default)* | `veriloop init` | `AGENTS.md`, `profile.yaml`, `dismissed.md` | Trying `veriloop` in 30 seconds; blocks test skipping, silent CI/rule edits, new deps, and giant diffs |
| **`standard`** | `veriloop init --tier standard` | `.veriloop/arch/architecture.yaml`, `rules/`, `adr/`, `pitfalls/`, `semgrep/` | Full 5-gate protection (module boundaries, cross-layer contract alerts, custom Semgrep rules) + AI review workflows |
| **`team`** | `veriloop init --tier team` | Adds `CODEOWNERS` owner routing & rule-change governance | Multi-developer repositories with `.github/CODEOWNERS` |

Useful extra flags for `veriloop init`:

```bash
veriloop init --tier standard --with-claude --with-hook --with-ci
```

- `--with-claude` — generates a tiny `CLAUDE.md` pointing Claude Code to `AGENTS.md`
- `--with-hook` — installs a `.git/hooks/pre-push` hook that runs `veriloop check --fast` before pushing
- `--with-ci` — generates `.github/workflows/veriloop.yml`

---

## 3. Your Daily Workflow

### Step A: Let AI (or yourself) write code as usual

Nothing changes about how you code. If you use an AI coding tool (Cursor, Claude Code, Antigravity, Codex CLI, etc.), it automatically reads `AGENTS.md`.

### Step B: Run a fast guardrail check before committing

```bash
veriloop check --fast
```

- Runs in seconds on your changed files against your base branch (default `main`).
- Prints each gate as `PASS`, `WARN`, `FAIL`, or `SKIPPED` (unconfigured gates skip cleanly — no noisy failures).
- Every `ERROR` includes a clear fix hint that you (or your AI agent) can act on immediately.

Want to run your test suite too and record the result?

```bash
veriloop check --fast --test-cmd "pytest -q"
```

Want to scan the entire repository (great for CI or right before opening a PR)?

```bash
veriloop check --full --base main
```

### Step C: Fix errors (or explicitly authorize intentional rule/test changes)

Sometimes you *genuinely* intend to update CI workflows, `.veriloop/` rules, or delete an obsolete test file. Because `veriloop` blocks silent edits to protected files, authorize intentional changes in your commit message or PR title/label:

- Changing `.veriloop/` policies or `.github/workflows/**`: include `[arch-change]` or `[guardrail-update]` in your commit message (or add the `arch-change` / `guardrail-update` PR label).
- Deleting a test file intentionally: include `[test-update]` in your commit message (or add the `test-update` PR label).

> See [Configuration & 5 Gates](./configuration-and-gates.md) for full details on every gate and how to tune thresholds.

---

## 4. Try the 1-Minute Sandbox Demo

Want to see `veriloop` catch 6 real-world bugs before touching your own repository? Clone this repo and run the built-in demo generator:

```bash
python examples/fullstack-demo/setup_demo.py --target /tmp/veriloop-demo
cd /tmp/veriloop-demo
veriloop check --fast --base main
```

It creates an isolated Git repository with a planted branch containing a reverse architecture import, `@pytest.mark.skip`, a tampered `dismissed.md` file, a cross-layer SQL/backend truncation bug, a missing spec requirement, and a false-positive bait. See [Fullstack Demo](../../examples/fullstack-demo/README.md) for the breakdown.

---

## 5. Common Troubleshooting

### `Error: Base ref 'main' does not exist...`
Your repo either uses `master` (or another default branch) or is a shallow Git clone.
- Pass the actual branch explicitly: `veriloop check --fast --base master` (or update `base_branch` in `.veriloop/profile.yaml`).
- In CI or shallow clones, fetch history first (`fetch-depth: 0` in `actions/checkout@v6`, or `git fetch origin main`).

### Gate 2 blocks my local uncommitted edit to `.veriloop/profile.yaml` or `.github/workflows/`
This is intentional (`SEC-1` protection) — uncommitted working-tree edits to protected policy/CI files always fail local checks so an AI agent cannot silently weaken rules. Once you've reviewed the change, commit it with `[guardrail-update]` or `[arch-change]` in the commit message and re-run `veriloop check`.

### `veriloop check` says `gate-1-architecture` or `gate-5-rules` is `SKIPPED`
Totally normal in `lite` tier or when you haven't defined module boundaries (`.veriloop/arch/architecture.yaml`) or custom pattern/Semgrep rules (`.veriloop/rules/patterns.yaml`, `.veriloop/patterns/*.yaml`, or `.veriloop/semgrep/*.yaml`) yet. Unconfigured gates never fail your build.

### `--test-cmd` timed out (exit code `124`)
`--test-cmd` defaults to a `600`-second timeout to prevent hung test runners. Override it via `--test-timeout 1200`, environment variable `VERILOOP_TEST_TIMEOUT=1200`, or `loop.test_cmd_timeout_sec` in `.veriloop/profile.yaml`.

---

## Next Steps

- Automate checks on every PR -> [GitHub Actions Guide](./github-actions.md)
- Connect Claude Code, Antigravity, Cursor, or Codex CLI -> [AI Coding Agents Guide](./ai-agents.md)
- Customize module boundaries, thresholds, and CLI flags -> [Configuration & 5 Gates](./configuration-and-gates.md)
