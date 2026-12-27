"""LanguageAdapter protocol and plugin registry (ADP-5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class ImportEdge:
    """Directed dependency from `source_file` to `target_file`."""

    source_file: str
    target_file: str
    line: int
    raw_import: str


@dataclass
class AdapterScanResult:
    """Result returned by a LanguageAdapter scan."""

    adapter_name: str
    mode: str  # "ast" | "tool" | "fallback" | "skipped"
    edges: list[ImportEdge] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@runtime_checkable
class LanguageAdapter(Protocol):
    name: str
    extensions: tuple[str, ...]

    def supports(self, files: list[str]) -> bool:
        ...

    def extract_imports(
        self,
        repo_root: Path,
        target_files: list[str],
        all_repo_files: list[str],
    ) -> AdapterScanResult:
        ...


_CUSTOM_ADAPTERS: list[LanguageAdapter] = []


def register_adapter(adapter: LanguageAdapter) -> None:
    """Register an additional custom LanguageAdapter at runtime."""
    if not any(existing.name == adapter.name for existing in _CUSTOM_ADAPTERS):
        _CUSTOM_ADAPTERS.append(adapter)


def get_registered_adapters() -> list[LanguageAdapter]:
    """Return built-in plus registered custom adapters."""
    from veriloop.adapters.go_list import GoListAdapter
    from veriloop.adapters.java_kotlin import JavaKotlinAdapter
    from veriloop.adapters.js_ts import JsTsAdapter
    from veriloop.adapters.python_ast import PythonAstAdapter

    adapters: list[LanguageAdapter] = [
        PythonAstAdapter(),
        JsTsAdapter(),
        GoListAdapter(),
        JavaKotlinAdapter(),
    ]
    adapters.extend(_CUSTOM_ADAPTERS)
    return adapters
