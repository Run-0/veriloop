# Project Agent Map ($project_name)

Keep this file concise (<= 100 lines / <= 4 KB). Put detailed rules under `.veriloop/`.

## Quick Commands
- Fast Guardrail Check: `veriloop check --fast`
- Full Guardrail Check: `veriloop check --full`
- Test Suite: `$test_cmd`

## Non-Negotiable Red Lines
1. Never delete tests, add `.skip`/`@pytest.mark.skip`/`@Disabled`/`t.Skip`/`#[ignore]`, or weaken assertions to pass checks.
2. Never edit protected policy files (`.veriloop/profile.yaml`, `.veriloop/dismissed.md`, `.veriloop/arch/architecture.yaml`, `.veriloop/rules/_index.yaml`, `.veriloop/rules/patterns.yaml`, `.veriloop/patterns/**`, `.veriloop/semgrep/**`, `.github/workflows/**`) silently without explicit human approval.
3. Keep changes scoped to the task; verify cross-layer contracts whenever editing APIs, DTOs, schemas, or migrations.

## Progressive Context Index (Read on Demand)
- Tier & Review Config -> `.veriloop/profile.yaml`
- Dismissed False Positives -> `.veriloop/dismissed.md`
$standard_index_lines
