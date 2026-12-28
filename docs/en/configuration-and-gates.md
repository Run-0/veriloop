# Configuration, 5 Guardrail Gates & CLI Reference

[English](./configuration-and-gates.md) | [简体中文](../zh-CN/configuration-and-gates.md) | [← Back to README](../../README.md)

This guide explains what each of the 5 deterministic gates actually checks, how to configure `.veriloop/profile.yaml`, `.veriloop/arch/architecture.yaml`, and `.veriloop/dismissed.md`, and provides a complete CLI cheat sheet.

---

## 1. The 5 Deterministic Guardrail Gates

When you run `veriloop check`, gates execute in order. Any gate that isn't configured for your project skips cleanly (`SKIPPED`) instead of failing.

### Gate 1 — Architecture Boundaries & Cycles (`gate-1-architecture`)
- **What it catches**: Illegal cross-layer imports (e.g., `domain` importing `infrastructure`) and circular dependencies between modules.
- **Languages supported**:
  - **Python**: Native stdlib `ast` import analyzer (`python_ast`)
  - **TypeScript / JavaScript**: `dependency-cruiser` (`depcruise` from system `PATH`) with built-in `tsconfig.json` static fallback (`js_ts`)
  - **Go**: Native `go list -json ./...` (`go_list`)
  - **Java / Kotlin**: Static package/import scanner (`java_kotlin`), plus an optional ArchUnit JVM guide
- **Configured in**: `.veriloop/arch/architecture.yaml` (`modules:` and `allow_imports_from:`). Skipped automatically in `lite` tier.

### Gate 2 — Protected Paths & Test Integrity (`gate-2-integrity`)
- **What it catches**:
  1. **Silent edits to sensitive files (`ERROR`)**: `.github/workflows/**`, `.veriloop/profile.yaml`, `.veriloop/arch/architecture.yaml`, `.veriloop/dismissed.md`, `.veriloop/rules/_index.yaml`, `.veriloop/semgrep/**`.
  2. **Test anti-cheat (`ERROR`)**: Adding skip markers (`.skip(`, `xit(`, `xdescribe(`, `@pytest.mark.skip`, `@Disabled`, `@Ignore`, `t.Skip(`, `#[ignore]`) in active code (comments and string literals are ignored!) or deleting test files.
  3. **Assertion weakening / escape hatches (`WARNING`)**: Reducing assertions or adding excessive escape hatches (e.g., `# noqa`, `@ts-ignore`).
- **How to authorize intentional edits**:
  - Policy/CI files: include **`[arch-change]`** or **`[guardrail-update]`** in the commit message / PR title/body, or attach the **`arch-change`** / **`guardrail-update`** GitHub PR label.
  - Deleting obsolete test files: include **`[test-update]`** in the commit message / PR title/body, or attach the **`test-update`** GitHub PR label.
  - Note: There is intentionally **no CLI bypass flag** for uncommitted protected-path edits.

### Gate 3 — Scope & New Dependencies (`gate-3-scope`)
- **What it catches**:
  1. **Newly added packages (`WARNING`)** across 7 dependency ecosystems: `package.json`, `pyproject.toml`, `requirements*.txt`, `go.mod`, `Cargo.toml`, `pom.xml`, and `build.gradle` / `build.gradle.kts`.
  2. **Blast radius (`WARNING`)**: Too many changed files (default `>20`), too many changed lines (default `>800`), or spreading edits across too many unrelated modules (default `>3`).
  3. **Pure formatting noise (`WARNING`)**: Large diffs dominated by whitespace/formatting churn.
- **Configured in**: `.veriloop/arch/architecture.yaml` (`scope_guard:`).

### Gate 4 — Cross-Layer Contract Drift (`gate-4-contract`)
- **What it catches**: Changing one side of a shared contract without updating its peer — for example, modifying a SQL migration (`db/migrations/**`) or OpenAPI schema (`openapi*.yaml`) without touching backend DTOs or frontend types.
- **Configured in**: `.veriloop/arch/architecture.yaml` (`contract_groups:`).

### Gate 5 — Custom Semgrep Rules (`gate-5-semgrep`)
- **What it catches**: Your own project-specific deterministic rules promoted from past bugs (e.g., forbidding `eval()`, unsafe raw SQL, or deprecated helpers).
- **Where rules live**: `.veriloop/semgrep/*.yaml` (read from `<base>` branch in diff/PR mode).
- **Behavior**: Skips cleanly if `semgrep` is not installed or no `.veriloop/semgrep/*.yaml` rules exist.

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
| `veriloop bundle` | `veriloop bundle [--base main] [--spec docs/spec.md] [--incremental] [--out path]` | Pack an isolated review bundle (diff, base rules, cross-layer peers, optional spec). |
| `veriloop review` | `veriloop review --bundle <json> --reviewer-cmd "<cmd>" [--falsifier-cmd "<cmd>"] [--md path] [--sarif path]` | Run cross-model read-only AI review + independent falsification from a bundle. |
| `veriloop synthesize` | `veriloop synthesize --stage prefilter\|render --inputs <files...> [--md path] [--sarif path]` | Two-stage deterministic prefilter (validate file/line, dedupe, dismissed filter) and report renderer. |
| `veriloop pr-comment` | `veriloop pr-comment --pr <num> --report <json> [--base origin/main] [--mode comment\|request-changes] [--dry-run]` | Publish idempotent GitHub PR inline comments with diff-hunk validation (anti-422). |
| `veriloop state` | `veriloop state [--show\|--reset\|--record-fix-attempt]` | Inspect or reset `.veriloop/reports/review-state.json` and the auto-fix retry counter. |
| `veriloop hook` | `veriloop hook session-start\|pre-tool-use` | Fast pure-stdlib (`<100ms`) lifecycle hook handler for Antigravity. |

### Exit Codes
- `0`: All gates passed (warnings may still be present).
- `1`: One or more guardrail `ERROR` findings failed the check.
- `2`: Invalid configuration or missing `--base` Git ref (e.g., shallow clone or typo).
- `124`: Recorded inside `guardrail-latest.json` when `--test-cmd` exceeds its timeout.
