# Changelog

All notable changes to `veriloop` are documented in this file.

## [0.2.3] - 2027-01-02

### Added
- **Deterministic Self-Check (`veriloop doctor`, `gates/doctor.py`, `cli.py`)**: Scans `profile.yaml` (`codeowners_path`), `architecture.yaml` (module/contract/ratchet globs, ADR refs), `_index.yaml` (`paths`, `rule_files`, `sync_docs`), `patterns/*.yaml` (dead globs excluding `match_path_only` bans, `related_docs`, and opt-in `verify_exists` symbol/table anchors), `dismissed.md` (expired waivers & dead scopes), pitfall/ADR metadata globs, and doc budgets/dead paths (`--strict`, `--json`).
- **Deterministic Doc Guard & `_index.yaml` `sync_docs` (`gate-6-docs`, `gates/gate6_docs.py`, `config.py`, `cli.py`)**: Validates Markdown links, repo-anchored backtick paths (`check_backtick_paths: "maps" | "all" | "off"`), `AGENTS.md` line/byte budget (`<= 100` lines / `<= 4096` bytes), and `_index.yaml` `sync_docs` change-to-doc linkage; added `veriloop check --strict` to upgrade Gate 6 warnings to blocking errors and `validate_rules_index_dict()`.
- **Optional Language Hygiene Adapters & CSS/SCSS Ratchet Template (`adapters/hygiene.py`, `gate5_semgrep.py`, `architecture.yaml.tpl`)**: Added pluggable SEC-1-safe `HygieneAdapter` registry (`shell=False`, system `PATH` only, graceful skip when uninstalled) with built-in `ruff`, `vulture`, `knip`, and `mvn-dep-analyze` adapters under opt-in `hygiene_tools`, and added `**/*.css` / `**/*.scss` to the default `file_size_ratchet.include_globs` template.

### Fixed
- **Gate 2 Python AST & Net-Delta Assertion Weakening (`gates/gate2_integrity.py`)**: Replaced file-level line regex matching with per-function Python `ast` assertion strength comparison against `merge-base` (and net strong-assertion delta for non-Python tests), eliminating false positives on variable renames and defensive `assert x is not None` guards while still catching genuine weakening.
- **Gate 4 Contract Noise Reduction (`gates/gate4_contract.py`, `config.py`)**: Added per-group `exclude_globs` and optional `require_contract_signals`, tightened `_CONTRACT_SIGNAL_RE` to add HTTP route/API signals while excluding generic UI/formatter helpers, and suppressed comment-only and pure UI-formatter helper diffs.

## [0.2.2] - 2026-12-29

### Fixed
- **JS/TS Side-Effect ESM Imports (`adapters/js_ts.py`)**: Split side-effect imports (`import './mod.mjs'`) from `from`-based imports and prevented `import`/`export ... from` regexes from spanning across semicolons or quote-started side-effect imports (including ASI/no-semicolon files), ensuring Gate 1 catches file-level cycles initiated by side-effect imports.
- **Contract Auditor Sharding & Judge Peer Scoping (`review/bundler.py`, `review/synthesizer.py`)**:
  - `aicr-contract-auditor` slices now inline only contract-relevant rule docs (moving general engineering guides to lightweight `scoped_rule_refs`), enforce a `>= 40KB` net payload budget floor, and symmetrically chunk peers when a small set of changed files faces many peers — eliminating micro-shard fragmentation.
  - `slice_bundle_for_judge()` now embeds `contract_pairs` and `cross_layer_peer_files` into `aicr-judge.json` only for candidates with contract category or `aicr-contract-auditor` corroboration, drastically shrinking judge bundle size.
- **Complementary Pitfall/ADR Routing (`review/bundler.py`)**: `_classify_card_match()` now treats `applies_to` and explicit frontmatter `tags` (matched against `_index.yaml` `pitfall_tags`, without loose prose matching) as complementary OR criteria, while supporting explicit `strict_scope: true` opt-out for path-locked cards.
- **Cross-Category Deduplication Precision & Title Preservation (`review/synthesizer.py`, `agents/aicr-judge.md`)**: Tightened cross-category overlap merging so distinct defects inside the same method sharing an enclosing symbol in `trigger_path` are no longer over-merged when titles diverge; all merged candidates now preserve alternate titles (`merged_titles`) and categories (`merged_categories`) for judge inspection.
- **Candidate Schema Alias Tolerance & Drift Warnings (`review/synthesizer.py`, `cli.py`)**: Accepted `"file_path"` and `"path"` as fallback aliases for `"file"`, and added explicit `schema_warning_files` / `WARNING [SCHEMA]` alerts (elevating risk `>= MEDIUM` and protecting `review-state.json`) whenever 100% of items in an input file are dropped as invalid locations.

## [0.2.1] - 2026-12-29

### Added
- **Intra-Module File Cycle Detection (`gate1_arch.py`, `config.py`)**: Detects file-level circular imports within the same architectural module (`arch:circular-file-dependency`, configurable via `detect_file_cycles` default `true` and `file_cycle_level` default `"WARNING"`), without duplicating cross-module cycles.
- **Path-Only Pattern Rules (`pattern_engine.py`)**: Added `match_path_only: true` (and automatic handling for `\A` patterns) to flag prohibited paths across binaries, oversized (`>512KB`), and empty files at line 1 while ignoring deleted files.
- **Non-Destructive Hook Refresh (`init_cmd.py`, `cli.py`)**: `veriloop init --with-hook` now refreshes outdated veriloop-managed `.git/hooks/pre-push` hooks in place (leaving custom user hooks untouched) and preserves existing `.veriloop/profile.yaml` `tier` when `--tier` is omitted.
- **Exhaustive Judge Coverage Accounting (`synthesizer.py`, `cli.py`, `aicr-judge.md`)**: Stage 4 (`render`) verifies every Stage 2 prefiltered candidate ID (`prefiltered_count`, `missing_candidate_ids`, `--prefiltered` CLI option), flags missing candidates with risk `>= MEDIUM`, and uses a strict `verdict == "confirmed"` allowlist.

### Fixed
- **Direct-Push Base Resolution & POSIX `pre-push` Hook (`git_utils.py`, `pre-push.hook.tpl`)**: `resolve_base_ref()` now groups candidates by branch family (including slash-named branches like `release/v1` and offline remotes) to avoid `HEAD == base` empty diffs on unpushed direct commits without jumping to `HEAD~1`; `pre-push.hook.tpl` parses Git stdin `<local_ref> <local_sha> <remote_ref> <remote_sha>` tuples with CRLF safety and multi-ref/delete handling.
- **AICR Bundling, Slicing & Resilience (`bundler.py`, `synthesizer.py`, `cross_model.py`, `cli.py`)**:
  - Anchored slice/judge `bundles/` directories next to `--out` / `--bundle` with scoped stale cleanup; updated `--max-shard-chars` default to `60000`.
  - Added per-build git ref caching, module-boundary Best-Fit Decreasing audit sharding, compact root `audit_files` index under `--split-roles`, conditional rule-auditor shard emission with `shared_audit_shards` fallback, auto-sharding for large contract-auditor slices, and explicit `truncated_files` metadata.
  - Hardened `synthesize` against malformed/empty/non-UTF-8 JSON inputs (`malformed_input_files`, risk `>= MEDIUM`, preserving `review-state.json`); improved cross-category dedup via IoU + CJK/symbol semantic agreement and standardized the 10-value canonical `category` enum across all AICR prompts.
  - Improved `cross_layer_peer_files` keyword-window extraction for files `>200` lines, added `guardrail_summary` and `merge_base`-aligned `diff_source` to module-reviewer slices, and preserved `last_reviewed_sha` when the working tree is dirty (`working_tree_dirty: true`).
- **Pattern Engine, Hooks, Dismissals & Adapters (`pattern_engine.py`, `hooks_cmd.py`, `config.py`, `gate1_arch.py`, `gate4_contract.py`, `adapters/js_ts.py`, `pr_commenter.py`)**:
  - Stripped HTML comments in `parse_dismissed_md()` so template examples are never parsed as active waivers; stripped Python AST docstrings under `strip_comments: true`; prevented trailing inline `veriloop-allow` comments from exempting the next line; hardened `preset:secrets` (`allow_marker: ""`) and `preset:silent-exceptions` test exclusions; surfaced relaxed-scope previews in `rules-check`.
  - Extended pure-stdlib `hooks_cmd.py` to enforce project-configured `hard_deny_silent_edit` and `append_only_paths` (block and flow YAML) without adding PyYAML to the hook hot path.
  - Fixed `first-init` / `working_tree` SEC-1 messaging across CLI, synthesizer, Gate 4, and PR comments; improved `_pattern_specificity` glob scoring; added multi-level `tsconfig` `extends` resolution with child `baseUrl` re-anchoring and `depcruise --ts-config`; eliminated self-dogfooding adapter import cycles; synced bilingual docs and `skills/aicr/SKILL.md`.

## [0.2.0] - 2026-12-28

### Added
- **Zero-Dependency Native Pattern Rule Engine & Presets (`gate-5-rules`, `pattern_engine.py`, `veriloop rules-check`)**:
  - Unified Gate 5 into **`gate-5-rules`**: runs native cross-platform regex rules from `.veriloop/rules/patterns.yaml` and `.veriloop/patterns/*.{yaml,yml}` (strictly read from `<base>` per `SEC-1` and added to `DEFAULT_HARD_DENY_PATHS` / `hooks_cmd.py`), optionally layering `.veriloop/semgrep/*.yaml` when `semgrep` is installed.
  - Decoupled language-aware `strip_comments` (default `true`, preserving string literals) from `strip_strings` (default `false`), added `multiline` (`re.MULTILINE` with `[start_line, end_line]` overlap against `added_lines`) and opt-in `dotall: false`, plus line/previous-line `allow_marker` exemptions.
  - Built-in `presets` supporting both string shorthand (`- secrets`, `- silent-exceptions`) and object overrides (`name`, `level`, `paths`, `exclude_paths` merged additively onto preset defaults, `scope`).
  - Added pending working-tree rule count notice in Gate 5 summary and a read-only `veriloop rules-check [--paths ...]` preview command that validates local rules without writing `guardrail-latest.json` or SARIF.
- **Gate 2 Append-Only Path Guard (`protected_paths.append_only_paths`)**: Blocks modifications, deletions, and renames (`M`/`D`/`R` including `old_path`) of base-existing append-only artifacts (migrations, frozen schemas, proto contracts, ledgers) unless explicitly committed with `[append-only-override]` or exact `append-only-override` PR label (`[arch-change]`/`[guardrail-update]` do not bypass it).
- **Gate 3 Opt-In Incremental File-Size Ratchet (`scope_guard.file_size_ratchet`)**: Disabled by default (`enabled: false`), configurable `level: "ERROR" | "WARNING"`, enforces `max_new_file_lines` on new files and forbids growing oversized files relative to `git merge-base` (handling renames via `old_path`) without penalizing untouched legacy files.
- **Full Monorepo Adapter Auto-Discovery & SFC Support (`js_ts.py`, `python_ast.py`, `go_list.py`)**:
  - `js_ts.py`: Added `.vue` and `.svelte` `<script>` line-preserving extraction (never bypassed by `depcruise`), auto-discovery of `tsconfig.json` / `tsconfig.app.json` / `jsconfig.json` / `vite.config.{js,ts,mjs,mts}` bound by nearest ancestor directory (zero JS execution), plus optional explicit `architecture.yaml` `path_aliases`.
  - `python_ast.py`: Auto-discovers nested Python project roots (`pyproject.toml` / `setup.py` / `setup.cfg` and nested `src/`) with per-root isolated module indices to prevent cross-service package collisions.
  - `go_list.py`: Discovers all `go.mod` directories across multi-module Go monorepos (skipping `vendor/` and `testdata/`), aggregating packages with partial-failure tolerance.
- **AICR Context Slicing & Full-Module `--audit` Mode (`bundler.py`, `synthesizer.py`, `cross_model.py`, `aicr-judge.md`)**:
  - `veriloop bundle --split-roles` writes lean role-specific slices under `.veriloop/reports/bundles/` (sharding large `aicr-module-reviewer` diffs and enforcing `MAX_TOTAL_DIFF_CHARS = 180_000`); `synthesize --stage prefilter --bundle` emits candidate-scoped `bundles/aicr-judge.json`; `cross_model.py` uses both automatically.
  - `veriloop bundle --audit <paths...>` packs balanced source shards (`--max-shard-files`, `--max-shard-chars`, `--include-tests`), paired with `synthesize --stage render --mode diff|audit`, `review.audit_max_findings` (default `50`), `review-state.json` isolation, collapsible `overflow_comments` details, `cross_model.py` `review_mode` pass-through, and updated `aicr-judge.md` Rule #5.

### Security
- **Path Traversal Hardening in Synthesizer (`synthesizer.py`)**: `_read_file_lines_safe()` now rejects empty paths, absolute POSIX/Windows paths, Windows drive prefixes, `..` traversal, and symlinks resolving outside `repo_root` via `.resolve()` + `is_relative_to()`, preventing untrusted LLM JSON findings from leaking host files into `verified_source_snippet`.

### Fixed
- **Gate 1 `forbid_imports_from` & Fast-Mode Source Counting (`gate1_arch.py`)**: Enforced `forbid_imports_from` (including blacklist-only modules without `allow_imports_from`) and counted only adapter-supported source files (`<= 600` default, configurable via `fast_full_graph_max_source_files`) instead of all repo assets.
- **Gate 2 `block_deleted_tests_without_tag: false` (`gate2_integrity.py`)**: Downgrades untagged test deletions to `WARNING` (`integrity:deleted-test-warning`) when configured `false`.
- **Gate 3 `Cargo.toml` & `pom.xml` Dependency Parsing (`gate3_scope.py`)**: Upgraded `Cargo.toml` to section-aware `tomllib` (+ Python 3.10 stdlib fallback) and `pom.xml` to stdlib XML `<dependencies>` parsing (excluding `<plugins>` and `<exclusions>`), eliminating metadata false positives.
- **Java/Kotlin Comment Stripping & Wildcard Imports (`java_kotlin.py`)**: Strips `//` and `/* ... */` comments with 16 KB package scan window and emits representative wildcard `.*` edges per distinct directory instead of truncating to `[:1]`.
- **Cross-Model CLI Retry & Partial Failure Handling (`cross_model.py`, `synthesizer.py`)**: Retries invalid JSON only on exit code `0` (never retrying non-zero exits or timeouts) and surfaces single-role failures in `coverage.failed_roles` instead of aborting the whole review.
- **CI Prompt Parity Guard (`.github/workflows/ci.yml`)**: Verifies `agents/aicr-*.md` and packaged `src/veriloop/prompts/aicr-*.md` stay byte-identical.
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
