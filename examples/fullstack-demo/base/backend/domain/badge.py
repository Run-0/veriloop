"""Domain model for user badges."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Badge:
    label: str
    max_length: int = 32
