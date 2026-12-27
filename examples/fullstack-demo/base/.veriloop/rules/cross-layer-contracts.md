# Cross-Layer Contracts

## `user_profile.badge`
- **Database DDL**: `db/migrations/001_create_user_profile.sql` -> `VARCHAR(32) NOT NULL DEFAULT ''`
- **Backend Application**: `backend/application/badge_service.py` -> max length `32`
- **Frontend Type**: `frontend/src/types/badge.ts` -> `MAX_BADGE_LENGTH = 32`
