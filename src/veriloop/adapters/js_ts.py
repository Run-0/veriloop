"""TypeScript / JavaScript dependency adapter (dependency-cruiser bridge + tsconfig fallback)."""

from __future__ import annotations

import json
import posixpath
import re
import shutil
import subprocess
from pathlib import Path

from veriloop.adapters.base import AdapterScanResult, ImportEdge
from veriloop.git_utils import to_posix

JS_TS_EXTENSIONS: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")

_IMPORT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""(?:^|[\s;])import\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?["']([^"']+)["']"""),
    re.compile(r"""(?:^|[\s;])export\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)["']([^"']+)["']"""),
    re.compile(r"""\brequire\s*\(\s*["']([^"']+)["']\s*\)"""),
    re.compile(r"""\bimport\s*\(\s*["']([^"']+)["']\s*\)"""),
)


def _strip_js_comments_preserving_lines(source: str) -> str:
    """Remove `//` and `/* ... */` comments while preserving line numbers."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_single = False
    in_double = False
    in_template = False
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_single:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
        elif in_double:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
        elif in_template:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "`":
                in_template = False
            i += 1
        else:
            if ch == "/" and nxt == "/":
                while i < n and source[i] != "\n":
                    i += 1
            elif ch == "/" and nxt == "*":
                i += 2
                while i < n:
                    if source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                        i += 2
                        break
                    if source[i] == "\n":
                        out.append("\n")
                    i += 1
            else:
                if ch == "'":
                    in_single = True
                elif ch == '"':
                    in_double = True
                elif ch == "`":
                    in_template = True
                out.append(ch)
                i += 1
    return "".join(out)


def _strip_jsonc_comments(raw: str) -> str:
    """Strip comments and trailing commas from tsconfig.json/jsconfig.json."""
    no_comments = _strip_js_comments_preserving_lines(raw)
    return re.sub(r",\s*([}\]])", r"\1", no_comments)


def _load_tsconfig_aliases(repo_root: Path) -> tuple[str, list[tuple[str, list[str]]]]:
    """Return `(base_url, [(alias_pattern, [target_patterns...])])` from tsconfig/jsconfig."""
    for name in ("tsconfig.json", "jsconfig.json", "frontend/tsconfig.json"):
        cfg_path = repo_root / name
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(_strip_jsonc_comments(cfg_path.read_text(encoding="utf-8", errors="replace")))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        opts = data.get("compilerOptions") or {}
        if not isinstance(opts, dict):
            continue
        cfg_dir = to_posix(cfg_path.parent.relative_to(repo_root))
        base_url = str(opts.get("baseUrl", ".") or ".")
        resolved_base = posixpath.normpath(posixpath.join(cfg_dir, base_url)) if cfg_dir != "." else posixpath.normpath(base_url)
        if resolved_base == ".":
            resolved_base = ""
        raw_paths = opts.get("paths") or {}
        aliases: list[tuple[str, list[str]]] = []
        if isinstance(raw_paths, dict):
            for pat, targets in raw_paths.items():
                if isinstance(targets, list):
                    aliases.append((str(pat), [str(t) for t in targets]))
        return resolved_base, aliases
    return "", []


def _resolve_candidate_path(candidate: str, file_set: set[str]) -> str | None:
    norm = to_posix(posixpath.normpath(candidate))
    if norm.startswith("../") or norm == ".":
        return None
    if norm in file_set:
        return norm
    # Strip .js/.mjs extension TS ESM imports sometimes use for .ts files
    stem = norm
    for ext in (".js", ".jsx", ".mjs", ".cjs"):
        if norm.endswith(ext):
            stem = norm[: -len(ext)]
            break
    for ext in JS_TS_EXTENSIONS:
        if f"{stem}{ext}" in file_set:
            return f"{stem}{ext}"
        if f"{norm}{ext}" in file_set:
            return f"{norm}{ext}"
    for ext in JS_TS_EXTENSIONS:
        idx = f"{norm}/index{ext}"
        if idx in file_set:
            return idx
    return None


def _resolve_specifier(
    source_file: str,
    specifier: str,
    file_set: set[str],
    base_url: str,
    aliases: list[tuple[str, list[str]]],
) -> str | None:
    if specifier.startswith("."):
        src_dir = posixpath.dirname(source_file)
        joined = posixpath.join(src_dir, specifier) if src_dir else specifier
        return _resolve_candidate_path(joined, file_set)

    # Try tsconfig paths aliases
    for pat, targets in aliases:
        if "*" in pat:
            prefix, suffix = pat.split("*", 1)
            if specifier.startswith(prefix) and specifier.endswith(suffix):
                mid = specifier[len(prefix) : len(specifier) - len(suffix) if suffix else None]
                for target in targets:
                    replaced = target.replace("*", mid)
                    joined = posixpath.join(base_url, replaced) if base_url else replaced
                    found = _resolve_candidate_path(joined, file_set)
                    if found:
                        return found
        elif specifier == pat:
            for target in targets:
                joined = posixpath.join(base_url, target) if base_url else target
                found = _resolve_candidate_path(joined, file_set)
                if found:
                    return found

    if base_url:
        found = _resolve_candidate_path(posixpath.join(base_url, specifier), file_set)
        if found:
            return found

    return None


def _find_depcruise_binary(repo_root: Path) -> str | None:
    local_bins = [
        repo_root / "node_modules" / ".bin" / "depcruise.cmd",
        repo_root / "node_modules" / ".bin" / "depcruise",
    ]
    for path in local_bins:
        if path.is_file():
            return str(path)
    return shutil.which("depcruise")


def _try_dependency_cruiser(
    repo_root: Path,
    targets: list[str],
    file_set: set[str],
) -> AdapterScanResult | None:
    binary = _find_depcruise_binary(repo_root)
    if not binary:
        return None
    try:
        res = subprocess.run(
            [binary, "--output-type", "json", "--no-config", *targets],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        payload = json.loads(res.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None

    edges: list[ImportEdge] = []
    for mod in payload.get("modules", []) or []:
        src = to_posix(str(mod.get("source", "")))
        if not src:
            continue
        for dep in mod.get("dependencies", []) or []:
            resolved = to_posix(str(dep.get("resolved", "")))
            if resolved and resolved in file_set and resolved != src:
                edges.append(
                    ImportEdge(
                        source_file=src,
                        target_file=resolved,
                        line=1,
                        raw_import=str(dep.get("module", resolved)),
                    )
                )
    return AdapterScanResult(
        adapter_name="js_ts",
        mode="tool",
        edges=edges,
        notes=["Resolved TS/JS dependency graph via dependency-cruiser."],
    )


class JsTsAdapter:
    """TS/JS adapter: prefers dependency-cruiser JSON bridge, falls back to static + tsconfig."""

    name = "js_ts"
    extensions = JS_TS_EXTENSIONS

    def supports(self, files: list[str]) -> bool:
        return any(to_posix(f).endswith(JS_TS_EXTENSIONS) for f in files)

    def extract_imports(
        self,
        repo_root: Path,
        target_files: list[str],
        all_repo_files: list[str],
    ) -> AdapterScanResult:
        js_targets = [to_posix(f) for f in target_files if to_posix(f).endswith(JS_TS_EXTENSIONS)]
        if not js_targets:
            return AdapterScanResult(adapter_name=self.name, mode="skipped")

        file_set = {to_posix(f) for f in all_repo_files}
        tool_result = _try_dependency_cruiser(repo_root, js_targets, file_set)
        if tool_result is not None:
            return tool_result

        base_url, aliases = _load_tsconfig_aliases(repo_root)
        edges: list[ImportEdge] = []

        for rel in js_targets:
            full = repo_root / rel
            if not full.is_file():
                continue
            try:
                raw = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            cleaned = _strip_js_comments_preserving_lines(raw)
            seen_on_file: set[tuple[str, int]] = set()
            for pat in _IMPORT_PATTERNS:
                for match in pat.finditer(cleaned):
                    spec = match.group(1).strip()
                    if not spec:
                        continue
                    lineno = cleaned.count("\n", 0, match.start(1)) + 1
                    resolved = _resolve_specifier(rel, spec, file_set, base_url, aliases)
                    if resolved and resolved != rel and (resolved, lineno) not in seen_on_file:
                        seen_on_file.add((resolved, lineno))
                        edges.append(
                            ImportEdge(
                                source_file=rel,
                                target_file=resolved,
                                line=lineno,
                                raw_import=spec,
                            )
                        )

        return AdapterScanResult(
            adapter_name=self.name,
            mode="fallback",
            edges=edges,
            notes=[
                "dependency-cruiser not detected; used static TS/JS import scanner (relative + tsconfig paths). "
                "Dynamic/computed imports require dependency-cruiser."
            ],
        )
