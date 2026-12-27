"""Domain model for user badges (feature branch with architecture violation)."""

from __future__ import annotations

from dataclasses import dataclass

# Planted Bug 2: domain layer illegally imports infrastructure
from backend.infrastructure.db import get_session


@dataclass(frozen=True)
class Badge:
    label: str
    max_length: int = 32

    def persistence_driver(self) -> str:
        return get_session()["driver"]
