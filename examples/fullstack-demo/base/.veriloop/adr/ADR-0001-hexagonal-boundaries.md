---
id: ADR-0001
title: Hexagonal architecture boundaries between domain and infrastructure
status: accepted
affects: ["backend/domain/**", "backend/infrastructure/**"]
enforced_by: ["arch:no-domain-to-infrastructure"]
date: 2026-01-01
---

## Context & Decision
`backend/domain/` must remain pure business logic and MUST NOT import `backend/infrastructure/`.
Use ports/interfaces injected from `backend/application/` instead.
