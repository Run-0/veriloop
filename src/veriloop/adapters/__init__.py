"""Pluggable language adapters for Gate 1 architecture dependency extraction."""

from __future__ import annotations

from veriloop.adapters.base import (
    AdapterScanResult,
    ImportEdge,
    LanguageAdapter,
    get_registered_adapters,
    register_adapter,
)
from veriloop.adapters.go_list import GoListAdapter
from veriloop.adapters.java_kotlin import JavaKotlinAdapter
from veriloop.adapters.js_ts import JsTsAdapter
from veriloop.adapters.python_ast import PythonAstAdapter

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
