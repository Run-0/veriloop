# Using `veriloop` with AI Coding Agents

[English](./ai-agents.md) | [简体中文](../zh-CN/ai-agents.md) | [← Back to README](../../README.md)

`veriloop` is tool-agnostic — it works with whichever AI coding assistant you already use, and optionally lets a **second read-only model** review code written by your primary agent.

---

## 1. Quick Setup by AI Tool

First, upgrade your repo to the `standard` tier (safe to run on existing repos — never overwrites your rules):

```bash
veriloop init --tier standard --with-claude --with-hook
```

Then follow the setup for your tool:

### Claude Code
1. `--with-claude` creates a root `CLAUDE.md` pointing Claude Code to `AGENTS.md` and `.veriloop/`.
2. To unlock built-in slash skills (`/aicr`, `/solo-signoff`, `/evolve`, `/doc-garden`, `/bootstrap`), install this repository as a Claude Code plugin (uses `.claude-plugin/plugin.json`, `skills/`, and `agents/`).

### Antigravity
This repository ships with native Antigravity plugin assets (`plugin.json`, `hooks.json`, `rules/AGENTS.md`, `skills/`, and `agents/`):
- `SessionStart` hook (`veriloop hook session-start`) injects compact project context automatically.
- Optional `PreToolUse` hook (`veriloop hook pre-tool-use`) can guard protected policy files before edits are written (disabled by default in `hooks.json` so you opt in explicitly).
- All hooks are pure Python stdlib (`<100ms` startup, fail-open).

### Cursor, Windsurf, Codex CLI, GitHub Copilot, Gemini CLI
- Every tool that reads `AGENTS.md` automatically picks up your project's guardrail rules and knows to run `veriloop check --fast` before finishing a task.
- Tools supporting the open `SKILL.md` standard can load the skills under `skills/` directly.
- Even without any plugin support, the standalone `veriloop` CLI works identically from any terminal or agent shell tool.

---

## 2. Built-In Slash Skills Explained (Plain Language)

When mounted as a plugin (Antigravity / Claude Code) or invoked via open `SKILL.md` skills, `veriloop` provides 5 focused workflows:

| Skill | When to Run It | What It Actually Does |
| :--- | :--- | :--- |
| **`/bootstrap`** | Setting up a new repo or upgrading tiers | Guides `veriloop init`, auto-detects your language stack, and wires up `architecture.yaml` / hooks / CI |
| **`/aicr`** | Before opening a PR or finishing a complex task | Runs **isolated multi-agent code review**: packs a clean diff bundle (`veriloop bundle`), dispatches parallel read-only reviewers (modules, contracts, rules, spec compliance), deduplicates via deterministic prefiltering, and has an independent read-only judge (`aicr-judge`) try to **disprove** false positives before showing you the Top-10 highest-confidence issues |
| **`/solo-signoff`** | After guardrails + `/aicr` finish | Gives you one concise, risk-tiered summary brief with 4 simple decisions: **Fix**, **Dismiss** (log false positive to `dismissed.md`), **Evolve** (save lesson to rules/pitfalls), or **Promote to CI** (turn recurring bug into a Semgrep / architecture rule) |
| **`/evolve`** | Right after fixing a tricky bug or reviewing feedback | Proposes concrete updates to `.veriloop/pitfalls/`, `.veriloop/adr/`, or rules — always asks for your confirmation before writing |
| **`/doc-garden`** | Periodically (e.g., once a month) | Audits `.veriloop/` rules and `AGENTS.md` size budget, flags dead file paths, expired dismissals, conflicting rules, and candidates to promote into deterministic CI checks |

---

## 3. Optional: Cross-Model Read-Only AI Review

Asking the same model that wrote your code to review it often leads to confirmation bias. `veriloop` lets you pipe an isolated review bundle into **any second read-only CLI agent** (e.g., Codex CLI reviewing Claude's code, or Claude reviewing Codex's code).

### Run Locally in 2 Commands

```bash
# 1. Pack an isolated review bundle with lean per-role slices
veriloop bundle --base main --split-roles --spec docs/spec.md --out .veriloop/reports/review-bundle.json

# 2. Run a read-only external reviewer CLI + independent falsification stage
veriloop review \
  --bundle .veriloop/reports/review-bundle.json \
  --reviewer-cmd "codex exec --sandbox read-only -" \
  --md .veriloop/reports/aicr-latest.md \
  --sarif .veriloop/reports/aicr-latest.sarif \
  --out .veriloop/reports/aicr-latest.json
```

### Existing-Code Module Audit (`--audit`)

To sweep an existing directory or module for latent bugs without a git diff, use `--audit` (generates balanced shards, skips tests/locks unless `--include-tests`, relaxes the confirmed display cap to `review.audit_max_findings`, and never mutates `review-state.json`):

```bash
veriloop bundle --audit src/billing --base main --split-roles --out .veriloop/reports/review-bundle.json
veriloop synthesize --stage render --inputs .veriloop/reports/judged.json --mode audit --base main --md .veriloop/reports/aicr-latest.md
```

Common read-only reviewer CLI examples:
- Codex CLI: `--reviewer-cmd "codex exec --sandbox read-only -"`
- Claude Code: `--reviewer-cmd "claude -p --allowedTools Read,Grep,Glob"`
- Separate falsifier judge (optional): add `--falsifier-cmd "<another-read-only-cli>"`

### Incremental Re-Reviews (Save Tokens on Follow-Up Commits)

After fixing issues from the first review, run an incremental bundle so only changes since the last reviewed commit (`last_reviewed_sha` in `.veriloop/reports/review-state.json`) are reviewed:

```bash
veriloop bundle --base main --incremental --out .veriloop/reports/review-bundle.json
```

### Publish Findings to a GitHub PR (Idempotent)

```bash
# Preview payload without posting
veriloop pr-comment --pr 42 --report .veriloop/reports/aicr-latest.json --base origin/main --dry-run

# Post inline comments (automatically supersedes older veriloop reviews and prevents HTTP 422 errors)
veriloop pr-comment --pr 42 --report .veriloop/reports/aicr-latest.json --base origin/main --mode comment
```

### Security Built Into `veriloop review`
- Commands are executed strictly with **`shell=False`** (blocking `;`, `&&`, `|` shell injection).
- `reviewer_cmd` / `falsifier_cmd` are **never** read from an untrusted working-tree `profile.yaml` — they must come from explicit CLI flags or the trusted `<base>` branch `profile.yaml`.
- Role prompts are loaded exclusively from the installed `veriloop` package (ignoring any tampered `agents/*.md` files inside the target repository).

---

## Next Steps

- Learn what each of the 5 gates checks and how to configure them -> [Configuration & 5 Gates](./configuration-and-gates.md)
- Run cross-model review automatically in GitHub Actions -> [GitHub Actions Guide](./github-actions.md)
