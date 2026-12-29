"""Python native AST import dependency extractor (100% deterministic, zero external deps)."""

from __future__ import annotations

import ast
from pathlib import Path

from veriloop.adapters.base import AdapterScanResult, ImportEdge
from veriloop.git_utils import to_posix

_PY_ROOT_MARKERS: frozenset[str] = frozenset({"pyproject.toml", "setup.py", "setup.cfg"})
_PY_SKIP_DIRS: frozenset[str] = frozenset(
    {".git", ".venv", "venv", "node_modules", "dist", "build", "__pycache__", ".tox", ".mypy_cache", ".pytest_cache"}
)


def _discover_python_roots(all_repo_files: list[str]) -> list[str]:
    """Discover repo-relative Python project root directories (deepest first, always includes `""`)."""
    roots: set[str] = {""}
    for rel in all_repo_files:
        posix = to_posix(rel)
        parts = posix.split("/")
        if parts[-1] not in _PY_ROOT_MARKERS:
            continue
        if any(seg in _PY_SKIP_DIRS for seg in parts[:-1]):
            continue
        roots.add("/".join(parts[:-1]))
    return sorted(roots, key=lambda r: (len(r.split("/")) if r else 0, r), reverse=True)


def _build_python_module_index_for_root(all_repo_files: list[str], root_dir: str) -> dict[str, str]:
    """Map dotted Python module names to repo-relative POSIX paths scoped to `root_dir`."""
    index: dict[str, str] = {}
    prefix = f"{root_dir}/" if root_dir else ""
    for rel in all_repo_files:
        posix = to_posix(rel)
        if not posix.endswith(".py"):
            continue
        if prefix:
            if not posix.startswith(prefix):
                continue
            inner = posix[len(prefix) :]
        else:
            inner = posix
        parts = inner[:-3].split("/")
        candidates: list[list[str]] = [parts]
        if len(parts) > 1 and parts[0] == "src":
            candidates.append(parts[1:])

        for mod_parts in candidates:
            if not mod_parts:
                continue
            if mod_parts[-1] == "__init__":
                dotted = ".".join(mod_parts[:-1])
            else:
                dotted = ".".join(mod_parts)
            if dotted and dotted not in index:
                index[dotted] = posix
    return index


def _build_python_module_index(all_repo_files: list[str]) -> dict[str, str]:
    """Backward-compatible repo-root Python module index."""
    return _build_python_module_index_for_root(all_repo_files, "")


def _nearest_python_root(rel_path: str, roots_deepest_first: list[str]) -> str:
    posix = to_posix(rel_path)
    for root in roots_deepest_first:
        if not root or posix.startswith(f"{root}/"):
            return root
    return ""


def _module_prefix_for_file(rel_path: str, root_dir: str = "") -> list[str]:
    """Return package parts for a Python source file relative to its Python project root."""
    posix = to_posix(rel_path)
    if root_dir and posix.startswith(f"{root_dir}/"):
        posix = posix[len(root_dir) + 1 :]
    parts = posix[:-3].split("/")
    if len(parts) > 1 and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        return parts[:-1]
    return parts[:-1]


def _resolve_dotted(dotted: str, module_index: dict[str, str]) -> str | None:
    """Resolve a dotted import path to the most specific matching repo file."""
    parts = [p for p in dotted.split(".") if p]
    while parts:
        candidate = ".".join(parts)
        if candidate in module_index:
            return module_index[candidate]
        parts.pop()
    return None


def _resolve_in_scope(
    dotted: str,
    local_index: dict[str, str],
    repo_index: dict[str, str],
    *,
    allow_repo_fallback: bool,
) -> str | None:
    found = _resolve_dotted(dotted, local_index)
    if found:
        return found
    if allow_repo_fallback and local_index is not repo_index:
        return _resolve_dotted(dotted, repo_index)
    return None


class PythonAstAdapter:
    """Extract Python import edges using stdlib `ast` with Monorepo project-root isolation."""

    name = "python_ast"
    extensions = (".py",)

    def supports(self, files: list[str]) -> bool:
        return any(to_posix(f).endswith(".py") for f in files)

    def extract_imports(
        self,
        repo_root: Path,
        target_files: list[str],
        all_repo_files: list[str],
    ) -> AdapterScanResult:
        py_targets = [to_posix(f) for f in target_files if to_posix(f).endswith(".py")]
        if not py_targets:
            return AdapterScanResult(adapter_name=self.name, mode="skipped")

        roots_deepest_first = _discover_python_roots(all_repo_files)
        root_indices: dict[str, dict[str, str]] = {
            r: _build_python_module_index_for_root(all_repo_files, r) for r in roots_deepest_first
        }
        repo_index = root_indices[""]
        edges: list[ImportEdge] = []
        notes: list[str] = []

        for rel in py_targets:
            full = repo_root / rel
            if not full.is_file():
                continue
            try:
                source = full.read_text(encoding="utf-8", errors="replace")
                tree = ast.parse(source, filename=rel)
            except SyntaxError as exc:
                notes.append(f"Skipped unparseable Python file {rel}: {exc.msg}")
                continue

            owner_root = _nearest_python_root(rel, roots_deepest_first)
            local_index = root_indices[owner_root]
            pkg_parts = _module_prefix_for_file(rel, owner_root)

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        resolved = _resolve_in_scope(
                            alias.name, local_index, repo_index, allow_repo_fallback=True
                        )
                        if resolved and resolved != rel:
                            edges.append(
                                ImportEdge(
                                    source_file=rel,
                                    target_file=resolved,
                                    line=getattr(node, "lineno", 1),
                                    raw_import=f"import {alias.name}",
                                )
                            )
                elif isinstance(node, ast.ImportFrom):
                    level = node.level or 0
                    allow_fallback = level == 0
                    base_parts: list[str]
                    if level > 0:
                        # level=1 -> current package; level=2 -> parent package, etc.
                        up = level - 1
                        if up > len(pkg_parts):
                            continue
                        base_parts = pkg_parts[: len(pkg_parts) - up] if up else list(pkg_parts)
                        if node.module:
                            base_parts.extend(node.module.split("."))
                    else:
                        base_parts = node.module.split(".") if node.module else []

                    mod_dotted = ".".join(base_parts)
                    # Try resolving `from pkg import submod` first, then `from pkg.mod import symbol`
                    matched_any = False
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        sub_dotted = f"{mod_dotted}.{alias.name}" if mod_dotted else alias.name
                        resolved = _resolve_in_scope(
                            sub_dotted, local_index, repo_index, allow_repo_fallback=allow_fallback
                        )
                        if resolved and resolved != rel:
                            matched_any = True
                            edges.append(
                                ImportEdge(
                                    source_file=rel,
                                    target_file=resolved,
                                    line=getattr(node, "lineno", 1),
                                    raw_import=f"from {'.' * level}{node.module or ''} import {alias.name}",
                                )
                            )
                    if not matched_any and mod_dotted:
                        resolved = _resolve_in_scope(
                            mod_dotted, local_index, repo_index, allow_repo_fallback=allow_fallback
                        )
                        if resolved and resolved != rel:
                            edges.append(
                                ImportEdge(
                                    source_file=rel,
                                    target_file=resolved,
                                    line=getattr(node, "lineno", 1),
                                    raw_import=f"from {'.' * level}{node.module or ''} import ...",
                                )
                            )

        return AdapterScanResult(adapter_name=self.name, mode="ast", edges=edges, notes=notes)
