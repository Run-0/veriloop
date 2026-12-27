# Changelog

All notable changes to `veriloop` are documented in this file.

## [0.1.1] - 2026-12-28

### Security
- **Path Traversal Hardening in Synthesizer (`synthesizer.py`)**: `_read_file_lines_safe()` now rejects empty paths, absolute POSIX/Windows paths, Windows drive prefixes, `..` traversal, and symlinks resolving outside `repo_root` via `.resolve()` + `is_relative_to()`, preventing untrusted LLM JSON findings from leaking host files into `verified_source_snippet`.

### Fixed
- **Fail-Fast `--base` Resolution (`git_utils.py`, `cli.py`)**: Explicit `--base <ref>` flags now raise `BaseRefNotFoundError` (exit code `2`) with actionable fetch guidance instead of silently falling back to `HEAD` (`0 file(s)` false green in shallow clones or typos).
- **PR Three-Dot `merge-base` Diff Semantics (`git_utils.py`)**: `collect_changes()` now computes `git merge-base <base> HEAD` so commits merged into `<base>` by teammates after branching are no longer flagged as reverse edits in Gate 2/3/4 or misaligned in `pr-comment`, while `SEC-1` policy loading continues reading strictly from the latest `<base>`.
- **Non-ASCII / Chinese Path Support & Windows UTF-8 Safety (`git_utils.py`, `cli.py`, `action.yml`)**: `run_git()` now passes `-c core.quotepath=false` so non-ASCII filenames are never octal-escaped; `cli.py` reconfigures stdio to UTF-8 and `action.yml` sets `PYTHONUTF8: "1"` to prevent `UnicodeEncodeError` on Windows runners.
- **GitHub Code Scanning SARIF Location Fallback (`gates/base.py`, `synthesizer.py`)**: Repository-level findings with `file="."` now resolve to a valid repository-relative file (`changed_files[0]`, falling back to `.veriloop/profile.yaml`) instead of emitting `"uri": "."`.
- **`--test-cmd` Timeout Guard (`gates/runner.py`, `cli.py`, `config.py`)**: Added bounded timeout execution (default `600s`, configurable via `--test-timeout`, `VERILOOP_TEST_TIMEOUT`, or `loop.test_cmd_timeout_sec`) returning structured exit code `124` on `TimeoutExpired`.
- **GitHub Enterprise Server (GHES) URL Support (`pr_commenter.py`)**: Replaced hardcoded `github.com` and `api.github.com` hosts with `GITHUB_SERVER_URL` and `GITHUB_API_URL` environment fallbacks.
- **Unix `file://` URI Rendering (`synthesizer.py`)**: Switched Markdown report location links to `Path.resolve().as_uri()`, eliminating the extra leading slash (`file:////...`) on POSIX hosts.
- **Gate 1 Fast-Mode Cycle Detection (`gate1_arch.py`)**: Tracks all import edges per `(src_module, dst_module)` pair so cycles introduced via a second file in an existing module are reliably caught in `--fast` mode.

### Changed
- **Core Architecture Consolidation (`constants.py`, `context.py`, `sarif.py`, `config.py`, `gate2_integrity.py`, `gate3_scope.py`)**:
  - Extracted pure-stdlib `veriloop.constants` shared by `config.py` and `hooks_cmd.py` (eliminating protected-path duplication while preserving the zero-PyYAML `<100ms` hook fast path).
  - Extracted immutable `RunContext.resolve()` in `veriloop.context`, replacing 6 duplicated base/diff/policy initialization blocks across `gates/` and `review/`.
  - Consolidated SARIF 2.1.0 serialization for both `veriloop check` and `aicr` into `veriloop.sarif`.
  - Added typed `ProfileConfig` / `ReviewConfig` / `LoopConfig` / `TeamConfig` dataclasses and non-blocking `validate_profile_dict()` / `validate_architecture_dict()` config warnings surfaced in `CheckReport`.
  - Upgraded Gate 3 `pyproject.toml` dependency parsing to stdlib `tomllib` on Python 3.11+ (with Python 3.10 fallback), hardened Gate 2 to ignore comments and string literals, added a `tests/fixtures/` regression sample library, and added CI version consistency checks across all manifests & docs.
- **GitHub Marketplace-Ready Composite Action (`action.yml`, `.github/workflows/ci.yml`, templates)**:
  - Upgraded GitHub Actions dependencies to Node 24 releases (`actions/checkout@v6`, `actions/setup-python@v6`, `github/codeql-action/upload-sarif@v4`).
  - Isolated `veriloop` installation inside `${RUNNER_TEMP:-/tmp}/veriloop-venv` with `actions/setup-python@v6` `update-environment: false`, avoiding global `PATH`/dependency pollution and PEP 668 errors.
  - Added auto-fetch of `origin/<base_ref>` on shallow clones, `github-token` (default `${{ github.token }}`), opt-in `upload-sarif`, opt-in `continue-on-guardrail-fail`, and `outputs` (`exit-code`, `sarif-path`, `report-path`).
  - Added `action-smoke` CI matrix job (`ubuntu-latest` + `windows-latest`) validating `uses: ./`, outputs, SARIF validity, and `PATH` isolation.
- **PEP 639 Packaging (`pyproject.toml`)**: Migrated to `license = "MIT"` + `license-files = ["LICENSE"]` (`setuptools>=77.0`), eliminating setuptools deprecation warnings ahead of the 2027-02-18 cutoff, and added isolated wheel build & install smoke tests to CI.
- **Marketplace Docs & Community Templates (`README.md`, `README.zh-CN.md`, templates)**: Added full GitHub Action usage examples, permissions, 13-input & 3-output tables, Fork PR security notes, synced `.veriloop/profile.yaml` protection across `AGENTS.md.tpl` and `skills/`, added README badges, and added GitHub Issue & PR templates.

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

### Security
- **Cross-Model Execution & Prompt Isolation**: `veriloop review` now trusts `review.reviewer_cmd` / `falsifier_cmd` only from `<base>` `.veriloop/profile.yaml` or explicit CLI flags, executes commands strictly with `shell=False` (`shlex.split` + cross-platform executable resolution), runs Stage 1 roles concurrently, and loads only package-bundled role prompts (`src/veriloop/prompts/*.md`) instead of target-repo `agents/*.md`.
- **Complete `SEC-1` Coverage**: Added `.veriloop/profile.yaml` to `hard_deny_silent_edit` and `PreToolUse` hook guards; enforced `<base>`-branch reading for `.veriloop/pitfalls/`, `.veriloop/adr/`, and Gate 5 `.veriloop/semgrep/*.yaml` rules on established repositories; restricted `js_ts` `depcruise` discovery to system `PATH` only (never executing repo `node_modules/.bin/`).
- **Strict Intent Tag & Idempotent `gh` Publishing**: Gate 2 requires bracketed tags (`[arch-change]`, `[guardrail-update]`, `[test-update]`) in commit messages and PR title/body (bare names accepted only as exact GitHub PR labels); `veriloop pr-comment` supersedes prior bot reviews on both REST API and local `gh` CLI paths.
