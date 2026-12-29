## Summary
Describe what this PR changes and why.

## Checklist
- [ ] `pytest -v` passes locally
- [ ] `veriloop check --full --base origin/main` passes with `0` errors
- [ ] No hardcoded personal paths (`E:\...`, `C:\Users\...`, `/Users/...`)
- [ ] If modifying protected policy/CI files (`.veriloop/profile.yaml`, `architecture.yaml`, `dismissed.md`, `_index.yaml`, `rules/patterns.yaml`, `patterns/**`, `semgrep/**`, `.github/workflows/**`), explain why and attach `[arch-change]` / `[guardrail-update]` (or matching PR label)
- [ ] Updated docs/tests for behavior changes
