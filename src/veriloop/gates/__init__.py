"""Guardrail gates package (Gates 1-4 in Phase 1, Gate 5 in Phase 2)."""

from __future__ import annotations

from veriloop.gates.base import CheckReport, Finding, GateResult
from veriloop.gates.runner import run_check

__all__ = ["CheckReport", "Finding", "GateResult", "run_check"]
