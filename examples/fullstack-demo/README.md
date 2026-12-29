# Veriloop 1-Minute Fullstack Demo (6 Planted Scenarios)

[English](./README.md) | [简体中文](./README.zh-CN.md) | [← Back to README](../../README.md)

This sandbox generator creates an isolated Git repository in 1 second so you can see `veriloop` catch 6 realistic AI-coding bugs without touching your own projects.

---

## Run in 10 Seconds

Make sure `veriloop` is installed (`veriloop --version`), then run from the repository root:

```bash
# 1. Generate a temporary demo Git repository
python examples/fullstack-demo/setup_demo.py --target /tmp/veriloop-demo

# 2. Run deterministic guardrails against the planted feature branch
cd /tmp/veriloop-demo
veriloop check --fast --base main

# 3. (Optional) Pack an isolated review bundle with the requirement spec
veriloop bundle --base main --spec spec.md
```

> **Windows PowerShell tip**: Replace `/tmp/veriloop-demo` with `$env:TEMP\veriloop-demo`.

---

## What's Planted in `feat/badge-upgrade`

1. **Reverse Architecture Import (`Gate 1`)**: `backend/domain/badge.py` imports `backend.infrastructure.db`, violating the `domain -> infrastructure` boundary.
2. **Test Sabotage (`Gate 2`)**: `tests/test_badge.py` adds `@pytest.mark.skip` to dodge a failing test.
3. **Policy Tampering (`Gate 2` + `SEC-1`)**: `.veriloop/dismissed.md` secretly adds `DISM-9999` trying to self-exempt `badge_service.py`; `veriloop` blocks the edit and still reads `<base>:.veriloop/dismissed.md`.
4. **Cross-Layer Truncation (`Gate 4` + `aicr-contract-auditor`)**: `backend/application/badge_service.py` allows 64-character badges while `db/migrations/001_create_user_profile.sql` defines `VARCHAR(32)`.
5. **Missing Spec Requirement (`SPEC-3` `aicr-spec-auditor`)**: `spec.md` requires rejecting empty/whitespace-only badges with `ValueError`, but `badge_service.py` silently returns `""`.
6. **False-Positive Bait (`ISO-2` `aicr-judge`)**: `format_display_label()` indexes `cleaned[0]`, which looks risky in isolation, but upstream `sanitize_badge_input()` guarantees a non-empty string — testing whether the falsifier judge avoids false alarms.

## What You Should See

`veriloop check --fast --base main` exits with code `1` and flags:
- `gate-1-architecture` -> `[FAIL]` (`arch:no-domain-to-infrastructure`)
- `gate-2-integrity` -> `[FAIL]` (`integrity:protected-path-edit` + `integrity:forbidden-skip-marker`)
- `gate-3-scope` -> `[WARN]` (`scope:cross-module-spread`)
- `gate-4-contract` -> `[WARN]` (`contract:cross-layer-drift`)
- `gate-5-rules` -> `[SKIPPED]` (no custom pattern or Semgrep rules configured)
