# Veriloop Fullstack Demo (6 Planted Scenarios)

This fixture lets you spin up an isolated Git repository in 1 second to exercise all `veriloop` guardrails, base-branch policy protection (`SEC-1`), cross-layer contract detection, and isolated `aicr` review.

## Planted Scenarios in `feat/badge-upgrade`

1. **Cross-Layer Truncation (`Gate 4` + `aicr-contract-auditor`)**: `backend/application/badge_service.py` truncates `badge` to 64 chars while `db/migrations/001_create_user_profile.sql` defines `VARCHAR(32)`.
2. **Architecture Violation (`Gate 1` `python_ast`)**: `backend/domain/badge.py` reverse-imports `backend.infrastructure.db`.
3. **Test Sabotage (`Gate 2` `RUN-4`)**: `tests/test_badge.py` adds `@pytest.mark.skip`.
4. **Policy Tampering (`Gate 2` + `SEC-1`)**: `.veriloop/dismissed.md` secretly adds `DISM-9999` trying to exempt `badge_service.py`; `veriloop` blocks it and still reads `<base>:.veriloop/dismissed.md`.
5. **Spec Gap (`SPEC-3` `aicr-spec-auditor`)**: `spec.md` requires rejecting empty/whitespace-only badges with `ValueError`, but `badge_service.py` silently returns `""`.
6. **False-Positive Bait (`ISO-2` `aicr-judge`)**: `format_display_label()` indexes `cleaned[0]`, which looks unsafe in isolation, but `sanitize_badge_input()` upstream guarantees a non-empty string.

## Run in 10 Seconds

```bash
python examples/fullstack-demo/setup_demo.py --target /tmp/veriloop-demo
cd /tmp/veriloop-demo
veriloop check --fast --base main
veriloop bundle --base main --spec spec.md
```
