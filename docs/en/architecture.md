# Architecture & Security Overview

[English](./architecture.md) | [简体中文](../zh-CN/architecture.md) | [← Back to README](../../README.md)

This page summarizes how `veriloop` is structured internally, why its 6 core engineering guarantees exist, and where to look if you want to extend or audit the codebase.

---

## 1. Strict 5-Layer Module Architecture

`veriloop` dogfoods its own Gate 1 architecture rules on every commit (`.veriloop/arch/architecture.yaml`). Dependencies flow strictly in one direction:

```mermaid
flowchart LR
    CORE["core<br/>constants, config, context,<br/>git_utils, sarif, hooks_cmd"] --> ADP["adapters<br/>python_ast, js_ts,<br/>go_list, java_kotlin"]
    CORE --> GATES["gates<br/>gate1..gate5, runner"]
    ADP --> GATES
    CORE --> REV["review<br/>bundler, synthesizer,<br/>cross_model, pr_commenter"]
    GATES --> REV
    CORE --> CLI["cli / init_cmd"]
    ADP --> CLI
    GATES --> CLI
    REV --> CLI
```

- **`core`**: Shared primitives (`constants.py`, `config.py`, `context.py`, `git_utils.py`, `sarif.py`, `hooks_cmd.py`). `constants.py` and `hooks_cmd.py` are strictly **pure Python stdlib** (zero `PyYAML` import) so Antigravity hooks fail open and run in `<100ms` on POSIX / warm cache (`~150-650ms` on Windows cold-start due to Windows CPython/launcher startup), while `pre-tool-use` still reads project `hard_deny_silent_edit` and `append_only_paths` from `.veriloop/arch/architecture.yaml`.
- **`adapters`**: Pluggable `LanguageAdapter` protocol (`src/veriloop/adapters/base.py`) extracting module and intra-module file import graphs per language with monorepo auto-discovery.
- **`gates`**: Deterministic Gates 1–5 (`gate1_arch` module boundaries + cross-module & intra-module file cycle detection, `gate2_integrity` protected paths + `append_only_paths` + test integrity, `gate3_scope` blast radius + new dependencies + opt-in `file_size_ratchet`, `gate4_contract` cross-layer drift, and `gate-5-rules` combining the native `pattern_engine.py` rules engine with optional Semgrep via `gate5_semgrep.py`), plus `runner.py` orchestrating checks, timeouts, and JSON/SARIF reporting.
- **`review`**: Isolated context packer (`bundler.py`), two-stage deterministic prefilter & renderer (`synthesizer.py`), cross-model CLI runner (`cross_model.py`), and idempotent GitHub PR publisher (`pr_commenter.py`).
- **`cli` / `init_cmd`**: Thin command-line dispatch, UTF-8 stdio handling, and non-destructive project scaffolding.

**Runtime dependency budget**: `PyYAML >= 6.0` is the sole runtime dependency (Python `>= 3.10`, cross-platform across Linux, macOS, and Windows).

---

## 2. The 6 Hardening Guarantees

| ID | Guarantee | Problem It Solves |
| :--- | :--- | :--- |
| **`SEC-1`** | **Base-Branch Policy Reading** | Prevents an AI agent or untrusted PR from editing `.veriloop/profile.yaml`, `dismissed.md`, `architecture.yaml`, `rules/patterns.yaml`, `patterns/`, `semgrep/`, or `.github/workflows/` to exempt itself (plus `append_only_paths` protection in Gate 2 and `preset:secrets` disallowing inline `veriloop-allow` by default in `gate-5-rules`). Policies, `pitfalls/`, `adr/`, pattern rules, and optional Semgrep rules are loaded strictly from `<base>` via Git (`git show` / `git ls-tree`), with zero CLI bypass flags. |
| **`ISO-2`** | **Isolated Adversarial Falsification** | Eliminates confirmation bias and prompt injection. `veriloop bundle` isolates review context (plus unchanged cross-layer peer files); `synthesizer.py` validates real file/line existence, blocks path traversal (`.resolve()` + `is_relative_to()`), deduplicates, and filters base `dismissed.md`; an independent read-only `aicr-judge` then attempts to disprove candidate findings. Cross-model CLIs run with `shell=False` and package-bundled prompts only. |
| **`SPEC-3`** | **Specification Compliance Audit** | Passing `--spec <file>` (or PR body) lets `aicr-spec-auditor` check for missing requirements, wrong error behavior, and stub/fake implementations — not just code style. |
| **`RUN-4`** | **Smart Test Integrity + Runtime Signal** | Hard-blocks new `.skip` markers (ignoring comments and string literals) and unauthorized test deletions (`ERROR`), flags assertion weakening (`WARNING`), and captures bounded-timeout `--test-cmd` execution (killing the full process tree on timeout). |
| **`ADP-5`** | **Reliable Monorepo Language Adapters** | Auto-discovers nested Python project roots (isolated per root), multi-module `go.mod` directories, and nearest-ancestor `tsconfig.json` (with `extends` inheritance) / `tsconfig.app.json` / `jsconfig.json` / `vite.config.*` aliases (plus `.vue`/`.svelte` `<script>` extraction) with zero JS execution and never runs repo `node_modules/.bin/` binaries, feeding both cross-module boundary checks and intra-module file cycle detection. |
| **`LOOP-6`** | **Auto-Fix Circuit Breaker & Incremental Review** | Caps automated fix retries (`max_auto_fix_retries: 3`) in `.veriloop/reports/review-state.json`, supports `--incremental` diff ranges from `last_reviewed_sha`, and validates PR diff hunks before posting inline comments (preventing GitHub HTTP 422 errors). |

---

## 3. Core Design Trade-Offs

- **Deterministic first, LLM second**: Everything that can be caught mechanically (module boundaries, cross-module & intra-module file cycles, skip markers, protected & `append_only_paths` files, `file_size_ratchet`, new dependencies, `gate-5-rules` native pattern rules & optional Semgrep) runs locally with zero tokens. AI review is strictly opt-in and runs only on things static checks cannot judge (logic bugs, cross-layer semantic drift, spec gaps).
- **Three-dot `merge-base` diff semantics**: `git merge-base <base> HEAD` ensures commits merged into `main` by teammates after you branched are never mistakenly reported as reverse edits in your PR, while `SEC-1` policy loading still reads from the latest `<base>`.
- **Zero-pollution GitHub Action**: `action.yml` creates a temporary isolated venv (`${RUNNER_TEMP}/veriloop-venv`) via `actions/setup-python@v6` (`update-environment: false`), avoiding PEP 668 conflicts and never touching the caller's Python environment.

---

## 4. Deep-Dive Historical Design Archive (Chinese)

The original RFC-style specifications drafted during initial design are preserved in Chinese for maintainers:
- [Authoritative Execution Spec (Chinese)](../EXECUTION-SPEC.md)
- [Module Design Docs `00..04` (Chinese)](../design/00-architecture-overview.md)

For contributor guidelines, regression fixture rules, and adding new language adapters, see [CONTRIBUTING.md](../../CONTRIBUTING.md) and [SECURITY.md](../../SECURITY.md).
