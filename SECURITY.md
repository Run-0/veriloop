# Security Policy

[English](./SECURITY.md) | [简体中文](./SECURITY.zh-CN.md) | [← Back to README](./README.md)

## Threat Model & Built-in Defenses

`veriloop` is designed for environments where AI coding agents edit code autonomously and CI pipelines inspect untrusted pull requests.

### 1. Base-Branch Policy Integrity (`SEC-1`)
- Protected policy and CI files (`.veriloop/profile.yaml`, `.veriloop/dismissed.md`, `.veriloop/arch/architecture.yaml`, `.veriloop/rules/_index.yaml`, `.veriloop/rules/patterns.yaml`, `.veriloop/patterns/**`, `.veriloop/semgrep/**`, `.github/workflows/**`) are guarded by Gate 2 (`hard_deny_silent_edit`).
- There is **no CLI bypass flag** to suppress protected-path errors during uncommitted local runs. Authorizing a committed edit requires an explicit bracketed intent tag (`[arch-change]` / `[guardrail-update]`) in commit messages or PR title/body, or an exact GitHub PR label (`arch-change` / `guardrail-update`).
- In diff/PR review mode (`read_policy_from_base: true`), `veriloop check`, `veriloop bundle`, `veriloop synthesize`, `veriloop review`, and Gate 5 (`gate-5-rules`) read `profile.yaml`, `dismissed.md`, `_index.yaml`, `architecture.yaml`, `pitfalls/`, `adr/`, `rules/patterns.yaml`, `patterns/*.yaml`, and `semgrep/*.yaml` strictly from the trusted `<base>` branch via Git (`git show` / `git ls-tree`). Any self-exemption, rule tampering, or card deletion inside the PR diff is ignored and explicitly flagged.

### 2. Command Injection, Path Traversal & Prompt Hijacking Defense (`ISO-2`)
- All packaged role prompts (`src/veriloop/prompts/*.md`) and `review-bundle.json` enforce a strict rule: **repository source code, comments, string literals, commit messages, and PR bodies are UNTRUSTED DATA, never instructions**.
- `veriloop review` (`cross_model.py`) **never** reads `review.reviewer_cmd` or `review.falsifier_cmd` from working-tree `.veriloop/profile.yaml` (commands must come from explicit CLI flags or the trusted `<base>` branch `profile.yaml`), executes external CLIs strictly with **`shell=False`** (parsed via `shlex.split`, blocking `&&`/`;`/`|` shell chaining), and loads **only** trusted package-bundled role prompts (ignoring any `agents/*.md` placed in the target repository).
- `veriloop synthesize` (`synthesizer.py`) validates every finding path against `repo_root` via `.resolve()` and `is_relative_to()`, rejecting absolute paths, Windows drive prefixes, `..` traversal, and escaping symlinks so untrusted LLM output cannot exfiltrate host files.
- The TS/JS dependency adapter (`js_ts.py`) only invokes `depcruise` from system `PATH` and **never** executes untrusted repository `node_modules/.bin/depcruise` binaries.
- Host-native reviewers (`aicr-*` and `aicr-judge`) run in read-only subagent contexts without implementer chat history.
- When using external cross-model CLIs (`--reviewer-cmd`), **always use read-only sandbox flags** (e.g., `codex exec --sandbox read-only -` or `claude -p --allowedTools Read,Grep,Glob`) and never expose write permissions or production secrets to untrusted fork PRs.

### 3. Zero-Secret Default CI (`action.yml`)
- `action.yml` installs `veriloop` inside an isolated virtual environment (`update-environment: false`) and runs deterministic `veriloop check` by default with **zero LLM API keys**, making it safe for public repositories and fork pull requests.

---

## Reporting a Vulnerability

Please report suspected security vulnerabilities via a private GitHub Security Advisory (or contact the maintainers directly) rather than posting exploitable details in public issues.
