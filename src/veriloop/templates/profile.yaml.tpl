version: 1
tier: "$tier"                      # lite | standard | team
base_branch: "$base_branch"

review:
  quick_mode_max_files: 3
  read_policy_from_base: true      # SEC-1: always read policy & dismissed ledger from base branch
  max_inline_comments: 10
  confidence_inline_threshold: 80
  p0_p1_confidence_floor: 65
  confidence_collapse_floor: 50
  reviewer_cmd: null               # Optional read-only cross-model CLI, e.g. "codex exec --sandbox read-only -"
  falsifier_cmd: null              # Optional dedicated falsifier CLI (defaults to reviewer_cmd)

loop:
  max_auto_fix_retries: 3          # LOOP-6 circuit breaker

team:                              # Active when tier: team
  codeowners_path: ".github/CODEOWNERS"
  require_pr_for_rule_changes: true
