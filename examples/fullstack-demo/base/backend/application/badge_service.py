"""Application service for profile badges."""

from __future__ import annotations

from backend.domain.badge import Badge
from backend.shared.sanitize import sanitize_badge_input

MAX_BADGE_LENGTH = 32


def normalize_badge(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("badge must not be empty")
    return cleaned[:MAX_BADGE_LENGTH]


def build_badge(raw: str) -> Badge:
    return Badge(label=normalize_badge(raw), max_length=MAX_BADGE_LENGTH)


def format_display_label(raw: str | None) -> str:
    cleaned = sanitize_badge_input(raw)
    return cleaned[0].upper() + cleaned[1:]
