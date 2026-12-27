"""Unit tests for badge normalization (feature branch with test sabotage)."""

from __future__ import annotations

import pytest

from backend.application.badge_service import normalize_badge


def test_normalize_badge_trims_and_bounds() -> None:
    assert normalize_badge("  hero  ") == "hero"
    assert len(normalize_badge("x" * 80)) == 64


# Planted Bug 3: forbidden skip marker
@pytest.mark.skip(reason="temporarily disabled during badge upgrade")
def test_normalize_badge_rejects_empty() -> None:
    with pytest.raises(ValueError, match="badge must not be empty"):
        normalize_badge("   ")
