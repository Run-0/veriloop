# Configuration, 5 Guardrail Gates & CLI Reference

[English](./configuration-and-gates.md) | [简体中文](../zh-CN/configuration-and-gates.md) | [← Back to README](../../README.md)

This guide explains what each of the 5 deterministic gates actually checks, how to configure `.veriloop/profile.yaml`, `.veriloop/arch/architecture.yaml`, and `.veriloop/dismissed.md`, and provides a complete CLI cheat sheet.

---

## 1. The 5 Deterministic Guardrail Gates

When you run `veriloop check`, gates execute in order. Any gate that isn't configured for your project skips cleanly (`SKIPPED`) instead of failing.

### Gate 1 — Architecture Boundaries & Cycles (`gate-1-architecture`)
- **What it catches**: Illegal cross-layer imports (e.g., `domain` importing `infrastructure`, via `allow_imports_from` and/or blacklist `forbid_imports_from`, matching the most specific module glob), circular dependencies between modules (`arch:circular-module-dependency`), and intra-module file-level circular imports (`arch:circular-file-dependency`, enabled by default via `detect_file_cycles: true` with `file_cycle_level: "WARNING"` or `"ERROR"`).
- **Languages supported (Monorepo-ready)**:
  - **Python**: Native stdlib `ast` analyzer (`python_ast`) with per-service project-root auto-discovery (`pyproject.toml` / `setup.py` / `setup.cfg` and nested `src/`)
  - **TypeScript / JavaScript / Vue / Svelte**: `dependency-cruiser` (`depcruise` from system `PATH`) + built-in static scanner for `.vue`/`.svelte` `<script>` blocks and nearest-ancestor `tsconfig.json` (with `extends` inheritance) / `tsconfig.app.json` / `jsconfig.json` / `vite.config.*` aliases (plus optional `path_aliases` override)
  - **Go**: Native `go list -json ./...` across all discovered `go.mod` directories (`go_list`)
  - **Java / Kotlin**: Comment-aware static package/import scanner (`java_kotlin`), plus an optional ArchUnit JVM guide
- **Configured in**: `.veriloop/arch/architecture.yaml` (`modules:`, `allow_imports_from:`, `forbid_imports_from:`, `detect_file_cycles:`, `file_cycle_level:`, optional `path_aliases:`, `fast_full_graph_max_source_files:`). Skipped automatically in `lite` tier.

### Gate 2 — Protected Paths, Append-Only Artifacts & Test Integrity (`gate-2-integrity`)
- **What it catches**:
  1. **Silent edits to sensitive files (`ERROR`)**: `.github/workflows/**`, `.veriloop/profile.yaml`, `.veriloop/arch/architecture.yaml`, `.veriloop/dismissed.md`, `.veriloop/rules/_index.yaml`, `.veriloop/rules/patterns.yaml`, `.veriloop/patterns/**`, `.veriloop/semgrep/**`.
  2. **Append-only artifact protection (`ERROR`)**: Optional `protected_paths.append_only_paths` blocks modifying, deleting, or renaming existing files (e.g., SQL migrations, frozen OpenAPI/Proto schemas) while allowing brand-new files.
  3. **Test anti-cheat (`ERROR`)**: Adding skip markers (`.skip(`, `xit(`, `xdescribe(`, `@pytest.mark.skip`, `@Disabled`, `@Ignore`, `t.Skip(`, `#[ignore]`) in active code (comments and string literals are ignored!) or deleting test files (set `block_deleted_tests_without_tag: false` to downgrade to `WARNING`).
  4. **Assertion weakening / escape hatches (`WARNING`)**: Reducing assertions or adding excessive escape hatches (e.g., `# noqa`, `@ts-ignore`).
- **How to authorize intentional edits**:
  - Policy/CI files: include **`[arch-change]`** or **`[guardrail-update]`** in the commit message / PR title/body, or attach the **`arch-change`** / **`guardrail-update`** GitHub PR label.
  - Append-only files: include **`[append-only-override]`** in the commit message / PR title/body, or attach the **`append-only-override`** GitHub PR label (`[arch-change]` does not bypass append-only paths).
  - Deleting obsolete test files: include **`[test-update]`** in the commit message / PR title/body, or attach the **`test-update`** GitHub PR label.
  - Note: There is intentionally **no CLI bypass flag** for uncommitted protected-path or append-only edits.

### Gate 3 — Scope, File-Size Ratchet & New Dependencies (`gate-3-scope`)
- **What it catches**:
  1. **Newly added packages (`WARNING`)** across 7 dependency ecosystems: `package.json`, `pyproject.toml`, `requirements*.txt`, `go.mod`, `Cargo.toml`, `pom.xml`, and `build.gradle` / `build.gradle.kts`.
  2. **Blast radius (`WARNING`)**: Too many changed files (default `>20`), too many changed lines (default `>800`), or spreading edits across too many unrelated modules (default `>3`).
  3. **Pure formatting noise (`WARNING`)**: Large diffs dominated by whitespace/formatting churn.
  4. **Opt-in incremental file-size ratchet (`ERROR` or `WARNING`, disabled by default)**: When `scope_guard.file_size_ratchet.enabled: true`, blocks oversized new files (`> max_new_file_lines`) and forbids growing existing oversized files relative to `git merge-base` without penalizing untouched legacy files.
- **Configured in**: `.veriloop/arch/architecture.yaml` (`scope_guard:`).

### Gate 4 — Cross-Layer Contract Drift (`gate-4-contract`)
- **What it catches**: Changing one side of a shared contract without updating its peer — for example, modifying a SQL migration (`db/migrations/**`) or OpenAPI schema (`openapi*.yaml`) without touching backend DTOs or frontend types.
- **Configured in**: `.veriloop/arch/architecture.yaml` (`contract_groups:`).

### Gate 5 — Native Pattern Rules, Presets & Optional Semgrep (`gate-5-rules`)
- **What it catches**:
  - Cross-platform zero-dependency regex rules with decoupled `strip_comments` (also strips Python docstrings via AST without touching code string literals) vs `strip_strings`, `multiline` + `added_lines` interval overlap, and `veriloop-allow` inline exemptions.
  - **Path-only existence rules (`match_path_only: true`)**: Match purely on target file path at line `1` without reading file contents — ideal for forbidding committed `.env`, `temp/**`, or binary/large artifacts (`>512KB` or binary files are still caught; rules with `pattern: "\\A"` also receive path-only handling).
  - **Built-in `presets`** (`secrets`, `silent-exceptions`, supporting both string shorthand and object overrides):
    - `preset:secrets` sets `allow_marker: ""` by default so inline `veriloop-allow` comments **cannot** silently bypass secret detection unless a project explicitly overrides `allow_marker` in an object preset entry.
    - `preset:silent-exceptions` excludes standard test globs (`tests/**`, `**/tests/**`, `**/__tests__/**`, `src/test/**`, `**/src/test/**`) by default while letting object overrides add extra `exclude_paths`.
  - Optional `.veriloop/semgrep/*.yaml` rules whenever `semgrep` is installed.
- **Where rules live**: `.veriloop/rules/patterns.yaml`, `.veriloop/patterns/*.yaml`, and `.veriloop/semgrep/*.yaml` (strictly read from `<base>` in diff/PR mode per `SEC-1`).
- **Local preview**: Run `veriloop rules-check [--paths ...]` to validate working-tree pattern rules and preview matches read-only (never writes `guardrail-latest.json` or SARIF; transparently notes when `scope: added_lines` rules are relaxed to full-file preview).
- **Behavior**: Skips cleanly when neither pattern rules nor Semgrep rules are configured (and shows `(+N pending rule file(s) in working tree)` if local unmerged rule files exist).

---

## 2. Configuration Files

### `.veriloop/profile.yaml`

Controls your tier, base branch, review thresholds, and timeout guards. Unknown keys or invalid types emit non-blocking `WARNING [CONFIG]` messages and fall back safely to defaults.

```yaml
version: 1
tier: "standard"                 # lite | standard | team
base_branch: "main"

review:
  quick_mode_max_files: 3
  read_policy_from_base: true    # Always read policies & dismissed.md from base branch
  max_inline_comments: 10
  audit_max_findings: 50         # Confirmed findings cap in --audit mode
  confidence_inline_threshold: 80
  p0_p1_confidence_floor: 65
  confidence_collapse_floor: 50
  reviewer_cmd: null             # Optional read-only cross-model CLI
  falsifier_cmd: null            # Optional dedicated falsifier CLI

loop:
  max_auto_fix_retries: 3        # Auto-fix circuit breaker limit
  test_cmd_timeout_sec: 600      # Timeout for --test-cmd (seconds)

team:                            # Active when tier: team
  codeowners_path: ".github/CODEOWNERS"
  require_pr_for_rule_changes: true
```

### `.veriloop/arch/architecture.yaml`

Generated automatically in `standard` / `team` tiers. Edit `modules` and `contract_groups` to match your repository layout:

```yaml
version: 1
project:
  name: "my-app"
  tier: "standard"
  stacks: ["python", "typescript"]

detect_file_cycles: true         # Intra-module file cycle detection (default: true)
file_cycle_level: "WARNING"      # "WARNING" (default) | "ERROR"

modules:
  - name: "domain"
    paths: ["src/domain/**"]
    allow_imports_from: ["domain", "shared"]
  - name: "application"
    paths: ["src/application/**"]
    allow_imports_from: ["domain", "application", "shared"]
  - name: "infrastructure"
    paths: ["src/infrastructure/**"]
    allow_imports_from: ["domain", "application", "infrastructure", "shared"]
  - name: "shared"
    paths: ["src/shared/**"]
    allow_imports_from: ["shared"]

scope_guard:
  max_files_changed_warn: 20
  max_lines_changed_warn: 800
  max_unrelated_modules_warn: 3
  flag_new_dependencies: true

contract_groups:
  - name: "api-dto-db"
    watch_globs:
      - "frontend/src/types/**"
      - "backend/schemas/**"
      - "db/migrations/**"
```

### `.veriloop/dismissed.md`

Record confirmed false positives or intentional exemptions (usually added via `/solo-signoff` or `/evolve`). In diff/PR mode, `veriloop` reads this file strictly from the base branch.

```markdown
### DISM-0001 | Ignore local dev seed credential in `scripts/dev_seed.py`
- **Scope**: `scripts/dev_seed.py`
- **Category**: `security/hardcoded-secret`
- **Reason**: Used strictly for local Docker seed data; excluded from production builds.
- **Expires**: `2027-12-31`
```

---

## 3. CLI Command Cheat Sheet

| Command | Common Usage | What It Does |
| :--- | :--- | :--- |
| `veriloop init` | `veriloop init [--tier lite\|standard\|team] [--with-claude] [--with-hook] [--with-ci]` | Initialize or upgrade `.veriloop/` non-destructively (`--force` overwrites). |
| `veriloop check` | `veriloop check [--fast\|--full] [--base main] [--test-cmd "pytest -q"] [--test-timeout 600] [--sarif path] [--json path]` | Run Gates 1–5 deterministic guardrails; writes `.veriloop/reports/guardrail-latest.json`. |
| `veriloop rules-check` | `veriloop rules-check [--paths src/app.py ...]` | Validate working-tree `.veriloop/rules/patterns.yaml` & `.veriloop/patterns/*.yaml` and preview matches read-only (never writes reports). |
| `veriloop bundle` | `veriloop bundle [--base main] [--split-roles] [--audit <paths...>] [--spec docs/spec.md] [--incremental] [--out path]` | Pack an isolated diff or full-module `--audit` review bundle (optionally writing lean per-role / shard slices under `<out-dir>/bundles/`, default `.veriloop/reports/bundles/`). |
| `veriloop review` | `veriloop review --bundle <json> --reviewer-cmd "<cmd>" [--falsifier-cmd "<cmd>"] [--md path] [--sarif path]` | Run cross-model read-only AI review (role-sliced + judge-sliced) from a diff or `--audit` bundle. |
| `veriloop synthesize` | `veriloop synthesize --stage prefilter\|render --inputs <files...> [--bundle path] [--mode diff\|audit] [--md path] [--sarif path]` | Two-stage deterministic prefilter (validate file/line, dedupe, dismissed filter, emit lean `aicr-judge.json`) and report renderer. |
| `veriloop pr-comment` | `veriloop pr-comment --pr <num> --report <json> [--base origin/main] [--mode comment\|request-changes] [--dry-run]` | Publish idempotent GitHub PR inline comments with diff-hunk validation (anti-422). |
| `veriloop state` | `veriloop state [--show\|--reset\|--record-fix-attempt]` | Inspect or reset `.veriloop/reports/review-state.json` and the auto-fix retry counter. |
| `veriloop hook` | `veriloop hook session-start\|pre-tool-use` | Pure-stdlib lifecycle hook handler for Antigravity (reads project `hard_deny_silent_edit` & `append_only_paths`; `<100ms` POSIX / warm cache). |

### Antigravity Hooks Notes (`veriloop hook`)
- **Project-aware `pre-tool-use` guard**: Staying 100% pure Python stdlib (zero `PyYAML` import), `veriloop hook pre-tool-use` enforces both built-in `SEC-1` protected paths and project-configured `protected_paths.hard_deny_silent_edit` and `protected_paths.append_only_paths` in `.veriloop/arch/architecture.yaml`. Matching `hard_deny_silent_edit` paths prompt for confirmation (`decision: "ask"`) on any write/edit; matching `append_only_paths` prompt (`decision: "ask"`) **only when the target file already exists on disk**, allowing brand-new append-only files (such as new migrations) to be created freely.
- **Startup latency & Windows cold-start**: `veriloop hook session-start` completes in `<100ms` on POSIX / warm cache. On **Windows cold starts**, expect **`~150–650ms`** due to Windows CPython and console-launcher startup overhead (still well within Antigravity's hook timeout, and fail-open on error).

### Exit Codes
- `0`: All gates passed (warnings may still be present).
- `1`: One or more guardrail `ERROR` findings failed the check.
- `2`: Invalid configuration or missing `--base` Git ref (e.g., shallow clone or typo).
- `124`: Recorded inside `guardrail-latest.json` when `--test-cmd` exceeds its timeout.
