"""Go native `go list -json ./...` dependency adapter (ADP-5, zero third-party deps)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from veriloop.adapters.base import AdapterScanResult, ImportEdge
from veriloop.git_utils import to_posix


def _parse_go_list_stream(raw: str) -> list[dict[str, Any]]:
    """Parse concatenated JSON objects emitted by `go list -json ./...`."""
    decoder = json.JSONDecoder()
    idx = 0
    n = len(raw)
    objs: list[dict[str, Any]] = []
    while idx < n:
        while idx < n and raw[idx].isspace():
            idx += 1
        if idx >= n:
            break
        obj, end = decoder.raw_decode(raw, idx)
        if isinstance(obj, dict):
            objs.append(obj)
        idx = end
    return objs


def _go_pkg_rel_dir(repo_root: Path, raw_dir: str) -> str:
    try:
        rel_dir = to_posix(Path(raw_dir).resolve().relative_to(repo_root.resolve()))
    except ValueError:
        rel_dir = to_posix(raw_dir)
    return "" if rel_dir == "." else rel_dir


def _go_pkg_mod_key(repo_root: Path, pkg: dict[str, Any], rel_dir: str, imp_path: str) -> str:
    mod_info = pkg.get("Module")
    if isinstance(mod_info, dict) and mod_info.get("Dir"):
        return _go_pkg_rel_dir(repo_root, str(mod_info["Dir"]))
    # Infer module root by stripping trailing segments shared with ImportPath (e.g. service-a/api + app/api -> service-a)
    dir_parts = [p for p in rel_dir.split("/") if p]
    imp_parts = [p for p in imp_path.split("/") if p]
    while len(dir_parts) > 1 and len(imp_parts) > 1 and dir_parts[-1] == imp_parts[-1]:
        dir_parts.pop()
        imp_parts.pop()
    return "/".join(dir_parts)


def _common_prefix_depth(dir_a: str, file_b: str) -> int:
    a_parts = [p for p in dir_a.split("/") if p]
    b_parts = [p for p in file_b.split("/")[:-1] if p]
    depth = 0
    for sa, sb in zip(a_parts, b_parts):
        if sa != sb:
            break
        depth += 1
    return depth


def extract_edges_from_go_packages(
    repo_root: Path,
    packages: list[dict[str, Any]],
    target_files: set[str],
) -> list[ImportEdge]:
    """Convert `go list -json` package descriptors into file-level ImportEdge records."""
    mod_import_to_file: dict[str, dict[str, str]] = {}
    global_candidates: dict[str, list[str]] = {}
    pkg_records: list[tuple[dict[str, Any], str, str]] = []

    for pkg in packages:
        imp_path = str(pkg.get("ImportPath", "")).strip()
        raw_dir = str(pkg.get("Dir", "")).strip()
        go_files = [str(f) for f in (pkg.get("GoFiles") or []) if str(f).endswith(".go")]
        if not imp_path or not raw_dir or not go_files:
            continue
        rel_dir = _go_pkg_rel_dir(repo_root, raw_dir)
        mod_key = _go_pkg_mod_key(repo_root, pkg, rel_dir, imp_path)
        first_file = to_posix(f"{rel_dir}/{go_files[0]}" if rel_dir else go_files[0])
        mod_import_to_file.setdefault(mod_key, {})[imp_path] = first_file
        cands = global_candidates.setdefault(imp_path, [])
        if first_file not in cands:
            cands.append(first_file)
        pkg_records.append((pkg, rel_dir, mod_key))

    edges: list[ImportEdge] = []
    for pkg, rel_dir, mod_key in pkg_records:
        go_files = [str(f) for f in (pkg.get("GoFiles") or []) if str(f).endswith(".go")]
        imports = [str(i) for i in (pkg.get("Imports") or [])]
        local_map = mod_import_to_file.get(mod_key, {})
        for fname in go_files:
            src_rel = to_posix(f"{rel_dir}/{fname}" if rel_dir else fname)
            if target_files and src_rel not in target_files:
                continue
            for dep in imports:
                target_file = local_map.get(dep)
                if not target_file:
                    cands = global_candidates.get(dep) or []
                    if len(cands) == 1:
                        target_file = cands[0]
                    elif len(cands) > 1:
                        scored = sorted(cands, key=lambda c: _common_prefix_depth(rel_dir, c), reverse=True)
                        if _common_prefix_depth(rel_dir, scored[0]) > _common_prefix_depth(rel_dir, scored[1]):
                            target_file = scored[0]
                if target_file and target_file != src_rel:
                    edges.append(
                        ImportEdge(
                            source_file=src_rel,
                            target_file=target_file,
                            line=1,
                            raw_import=dep,
                        )
                    )
    return edges


_GO_SKIP_DIRS = frozenset({"vendor", "testdata", "node_modules", ".git"})


def _discover_go_mod_dirs(all_repo_files: list[str], repo_root: Path) -> list[str]:
    """Discover all directories containing `go.mod` across a single- or multi-module repo."""
    dirs: set[str] = set()
    for rel in all_repo_files:
        posix = to_posix(rel)
        parts = posix.split("/")
        if parts[-1] != "go.mod":
            continue
        if any(seg in _GO_SKIP_DIRS for seg in parts[:-1]):
            continue
        parent = "/".join(parts[:-1])
        if (repo_root / posix).is_file():
            dirs.add(parent)
    if (repo_root / "go.mod").is_file():
        dirs.add("")
    return sorted(dirs)


class GoListAdapter:
    """Extract Go package import edges using native `go list -json ./...`."""

    name = "go_list"
    extensions = (".go",)

    def supports(self, files: list[str]) -> bool:
        return any(to_posix(f).endswith(".go") for f in files)

    def extract_imports(
        self,
        repo_root: Path,
        target_files: list[str],
        all_repo_files: list[str],
    ) -> AdapterScanResult:
        go_targets = {to_posix(f) for f in target_files if to_posix(f).endswith(".go")}
        if not go_targets:
            return AdapterScanResult(adapter_name=self.name, mode="skipped")

        go_bin = shutil.which("go")
        if not go_bin:
            return AdapterScanResult(
                adapter_name=self.name,
                mode="skipped",
                notes=["`go` toolchain not found on PATH; skipped Go dependency boundary scan."],
            )
        mod_dirs = _discover_go_mod_dirs(all_repo_files, repo_root)
        if not mod_dirs:
            return AdapterScanResult(
                adapter_name=self.name,
                mode="skipped",
                notes=["No go.mod found in repository; skipped `go list -json ./...`."],
            )

        raw_edges: list[ImportEdge] = []
        notes: list[str] = []
        succeeded = 0
        for mod_dir in mod_dirs:
            cwd = (repo_root / mod_dir) if mod_dir else repo_root
            label = mod_dir or "."
            try:
                res = subprocess.run(
                    [go_bin, "list", "-json", "./..."],
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                if res.returncode != 0 or not res.stdout.strip():
                    notes.append(f"`go list -json ./...` in {label} failed (exit {res.returncode}); skipped module.")
                    continue
                mod_pkgs = _parse_go_list_stream(res.stdout)
                for p in mod_pkgs:
                    if not isinstance(p.get("Module"), dict):
                        p["Module"] = {"Dir": str(cwd)}
                raw_edges.extend(extract_edges_from_go_packages(repo_root, mod_pkgs, go_targets))
                succeeded += 1
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                notes.append(f"`go list` error in {label}: {exc}")

        if succeeded == 0:
            return AdapterScanResult(
                adapter_name=self.name,
                mode="skipped",
                notes=notes or ["`go list -json ./...` produced no packages; skipped."],
            )

        seen_edges: set[tuple[str, str, str]] = set()
        edges: list[ImportEdge] = []
        for edge in raw_edges:
            key = (edge.source_file, edge.target_file, edge.raw_import)
            if key not in seen_edges:
                seen_edges.add(key)
                edges.append(edge)
        notes.insert(0, f"Resolved Go dependency graph via `go list -json ./...` ({succeeded}/{len(mod_dirs)} module(s)).")
        return AdapterScanResult(
            adapter_name=self.name,
            mode="tool",
            edges=edges,
            notes=notes,
        )
