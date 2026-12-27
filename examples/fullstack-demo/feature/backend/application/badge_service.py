"""Application service for profile badges (feature branch with planted bugs)."""

from __future__ import annotations

from backend.domain.badge import Badge
from backend.shared.sanitize import sanitize_badge_input

# Planted Bug 1: 64 chars exceeds DB VARCHAR(32) and frontend MAX_BADGE_LENGTH = 32
MAX_BADGE_LENGTH = 64


def normalize_badge(raw: str) -> str:
    cleaned = raw.strip()
    # Planted Bug 5: spec.md requires raising ValueError("badge must not be empty")
    if not cleaned:
        return ""
    return cleaned[:MAX_BADGE_LENGTH]


def build_badge(raw: str) -> Badge:
    return Badge(label=normalize_badge(raw), max_length=MAX_BADGE_LENGTH)


def format_display_label(raw: str | None) -> str:
    # False-positive bait (Scenario 6): sanitize_badge_input always returns len >= 1
    cleaned = sanitize_badge_input(raw)
    return cleaned[0].upper() + cleaned[1:]
