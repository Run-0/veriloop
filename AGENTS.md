# Project Agent Map (veriloop)

Keep this file concise (<= 100 lines / <= 4 KB).

## Quick Commands
- Fast Guardrail Check: `veriloop check --fast`
- Full Guardrail Check: `veriloop check --full`
- Unit & E2E Tests: `pytest -v`

## Non-Negotiable Red Lines
1. Respect clean package layering: `core` <- `adapters` <- `gates` <- `review` (no reverse imports or cycles).
2. Keep `src/veriloop/hooks_cmd.py` strictly Python stdlib only (no `PyYAML` import) for `<100ms` startup.
3. Never hardcode personal absolute paths (`E:\...`, `C:\Users\...`) anywhere in code, tests, or docs.
4. Never weaken tests, add skip markers, or modify protected `.veriloop/` policy files without human approval.

## Progressive Context Index (Read on Demand)
- Authoritative Execution Spec -> `docs/EXECUTION-SPEC.md`
- Tier & Review Config -> `.veriloop/profile.yaml`
- Architecture Boundaries -> `.veriloop/arch/architecture.yaml`
- Scoped Rules Index -> `.veriloop/rules/_index.yaml`
- Dismissed Ledger -> `.veriloop/dismissed.md`
