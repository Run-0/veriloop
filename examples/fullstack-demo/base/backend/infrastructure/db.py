"""Infrastructure database session provider."""

from __future__ import annotations


def get_session() -> dict[str, str]:
    return {"driver": "sqlite", "status": "ready"}
