---
id: PIT-0001
title: Application layer badge truncation exceeded DB VARCHAR(32)
status: active
severity: P1
tags: [contract, db, truncation]
applies_to: ["backend/application/badge_service.py", "db/migrations/*.sql"]
recurrence_count: 1
promoted_rule_id: null
---

## Root Cause
Application logic truncated `badge` to 64 chars while DB schema enforced `VARCHAR(32)`.

## Correct Pattern
Keep `MAX_BADGE_LENGTH = 32` aligned with `db/migrations/001_create_user_profile.sql`.
