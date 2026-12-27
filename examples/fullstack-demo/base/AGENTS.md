# Project Agent Map (fullstack-demo)

## Quick Commands
- Fast Guardrail Check: `veriloop check --fast --base main`
- Unit Tests: `pytest -v`

## Non-Negotiable Red Lines
1. `backend/domain/` MUST NOT import `backend/infrastructure/`.
2. Badge field length MUST stay consistent across `frontend/src/types/badge.ts`, `backend/application/badge_service.py`, and `db/migrations/001_create_user_profile.sql`.
3. Never add skip markers to tests or edit `.veriloop/dismissed.md` without approval.

## Progressive Context Index
- Architecture & boundaries -> `.veriloop/arch/architecture.yaml`
- Cross-layer contracts -> `.veriloop/rules/cross-layer-contracts.md`
- Scoped rule index -> `.veriloop/rules/_index.yaml`
- ADRs -> `.veriloop/adr/`
- Pitfalls -> `.veriloop/pitfalls/`
- Dismissed false positives -> `.veriloop/dismissed.md`
