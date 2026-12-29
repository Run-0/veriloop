"""LanguageAdapter protocol and core dependency edge data models (ADP-5)."""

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
