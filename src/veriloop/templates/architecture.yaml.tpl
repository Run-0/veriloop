version: 1
project:
  name: "$project_name"
  tier: "$tier"
  stacks: $stacks_yaml

# Gate 1: Module & layer boundaries (customize paths & allow_imports_from for your repo)
modules:
  - name: "domain"
    paths: ["src/domain/**", "backend/domain/**"]
    allow_imports_from: ["domain", "shared"]
  - name: "application"
    paths: ["src/app/**", "src/application/**", "backend/application/**"]
    allow_imports_from: ["domain", "application", "shared"]
  - name: "infrastructure"
    paths: ["src/infra/**", "src/infrastructure/**", "backend/infrastructure/**"]
    allow_imports_from: ["domain", "application", "infrastructure", "shared"]
  - name: "shared"
    paths: ["src/shared/**", "backend/shared/**"]
    allow_imports_from: ["shared"]

registered_top_dirs: $top_dirs_yaml

# Gate 2: Protected paths & test integrity (SEC-1 + RUN-4)
protected_paths:
  hard_deny_silent_edit:
    - ".github/workflows/**"
    - ".veriloop/semgrep/**"
    - ".veriloop/patterns/**"
    - ".veriloop/rules/patterns.yaml"
    - ".veriloop/profile.yaml"
    - ".veriloop/arch/architecture.yaml"
    - ".veriloop/dismissed.md"
    - ".veriloop/rules/_index.yaml"
  # Optional append-only artifacts (migrations, frozen schemas, proto v1):
  # append_only_paths:
  #   - "db/migrations/**"
  warn_on_edit:
    - ".veriloop/rules/**"
    - ".veriloop/adr/**"
    - "package-lock.json"
    - "pnpm-lock.yaml"
    - "poetry.lock"
    - "uv.lock"
    - "go.sum"
    - "Cargo.lock"
    - "pom.xml"
    - "build.gradle*"

test_integrity:
  enabled: true
  test_globs: ["tests/**", "test/**", "**/__tests__/**", "**/*test*", "**/*spec*"]
  block_deleted_tests_without_tag: true
  forbid_skip_markers:
    - ".skip("
    - "xit("
    - "xdescribe("
    - "@pytest.mark.skip"
    - "@Disabled"
    - "@Ignore"
    - "t.Skip("
    - "#[ignore]"
  max_escape_hatch_additions: 2

# Gate 3: Scope & weird maintenance guard
scope_guard:
  max_files_changed_warn: 20
  max_lines_changed_warn: 800
  max_unrelated_modules_warn: 3
  flag_new_dependencies: true
  # Optional opt-in incremental file-size ratchet (disabled by default):
  # file_size_ratchet:
  #   enabled: false
  #   level: "ERROR"            # ERROR | WARNING
  #   max_new_file_lines: 600
  #   forbid_oversized_growth: true
  #   include_globs: ["src/**", "**/*.css", "**/*.scss"]
  #   exclude_globs: ["tests/**"]

# Gate 4: Cross-layer contract groups
contract_groups:
  - name: "api-dto-db"
    watch_globs:
      - "frontend/src/types/**"
      - "src/types/**"
      - "**/dto/**"
      - "**/schema/**"
      - "**/schemas/**"
      - "openapi*.yaml"
      - "**/*.proto"
      - "db/migrations/**"
      - "**/*.sql"
    # Optional exclusions to prevent overlap across contract groups:
    # exclude_globs:
    #   - "db/migrations/*video*.sql"
    # Optional: only flag single-sided drift when schema/route/entity signals appear in diff:
    # require_contract_signals: false

# Gate 5: Native pattern rules (.veriloop/rules/patterns.yaml & .veriloop/patterns/*.yaml) + optional Semgrep
semgrep:
  enabled: true
  rule_dirs: [".veriloop/semgrep"]
  fail_on_severity: ["ERROR"]

# Optional opt-in language dead-code / unused-dependency adapters (gracefully skipped if CLI not installed):
# hygiene_tools:
#   enabled: false
#   timeout_sec: 60
#   tools:
#     - name: "ruff"             # Built-in: ruff | vulture | knip | mvn-dep-analyze
#       level: "WARNING"
#       run_in_fast: true
#     - name: "knip"
#       level: "WARNING"
#       run_in_fast: false

# Gate 6: Deterministic doc dead-path, AGENTS.md budget & _index.yaml sync_docs guard
# doc_guard:
#   enabled: true
#   level: "WARNING"             # ERROR | WARNING
#   agents_md_max_lines: 100
#   agents_md_max_bytes: 4096
#   check_backtick_paths: "maps" # maps (AGENTS.md & .veriloop/**) | all | off
#   sync_docs_level: "WARNING"   # ERROR | WARNING | INFO
#   check_paths: ["AGENTS.md", "docs/**/*.md", ".veriloop/**/*.md"]
#   ignore_paths: [".veriloop/reports/**"]
