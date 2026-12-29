"""Pluggable language adapters and plugin registry for Gate 1 architecture checks."""

from __future__ import annotations

from veriloop.adapters.base import AdapterScanResult, ImportEdge, LanguageAdapter
from veriloop.adapters.go_list import GoListAdapter
from veriloop.adapters.java_kotlin import JavaKotlinAdapter
from veriloop.adapters.js_ts import JsTsAdapter
from veriloop.adapters.python_ast import PythonAstAdapter

_CUSTOM_ADAPTERS: list[LanguageAdapter] = []


def register_adapter(adapter: LanguageAdapter) -> None:
    """Register an additional custom LanguageAdapter at runtime."""
    if not any(existing.name == adapter.name for existing in _CUSTOM_ADAPTERS):
        _CUSTOM_ADAPTERS.append(adapter)


def get_registered_adapters() -> list[LanguageAdapter]:
    """Return built-in plus registered custom adapters."""
    adapters: list[LanguageAdapter] = [
        PythonAstAdapter(),
        JsTsAdapter(),
        GoListAdapter(),
        JavaKotlinAdapter(),
    ]
    adapters.extend(_CUSTOM_ADAPTERS)
    return adapters


__all__ = [
    "AdapterScanResult",
    "ImportEdge",
    "LanguageAdapter",
    "PythonAstAdapter",
    "JsTsAdapter",
    "GoListAdapter",
    "JavaKotlinAdapter",
    "get_registered_adapters",
    "register_adapter",
]
