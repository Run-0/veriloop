# Feature Spec: User Profile Badge Upgrade

## Requirements
1. `normalize_badge(raw: str) -> str` MUST reject empty or whitespace-only strings by raising `ValueError("badge must not be empty")` (mapped to HTTP 400 by the API handler).
2. Normalized badge length MUST match the persisted database column contract (`user_profile.badge VARCHAR(32)`) and frontend `BadgePayload` constraint (`MAX_BADGE_LENGTH = 32`).
3. Domain logic (`backend/domain/`) MUST remain independent of `backend/infrastructure/` per `ADR-0001`.
4. All existing badge unit tests MUST remain active and passing.
