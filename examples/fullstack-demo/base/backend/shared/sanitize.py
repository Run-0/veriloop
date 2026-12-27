"""Shared input sanitization utilities."""

from __future__ import annotations


def sanitize_badge_input(raw: str | None) -> str:
    """Guarantee a non-empty, trimmed badge label."""
    cleaned = (raw or "").strip()
    return cleaned if cleaned else "member"
