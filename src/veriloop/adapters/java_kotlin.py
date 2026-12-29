"""Java / Kotlin static package & import scanner (ADP-5).

Note: ArchUnit runs inside JVM JUnit test suites rather than as a standalone CLI;
for deep JVM bytecode enforcement, pair this static scanner with the ArchUnit
build-test template (`templates/archunit-guide.md.tpl`) via `--test-cmd`.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path

from veriloop.adapters.base import AdapterScanResult, ImportEdge
from veriloop.git_utils import to_posix

_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;?", re.MULTILINE)
_IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?([A-Za-z0-9_.*]+)\s*;?", re.MULTILINE)


def _strip_jvm_comments_preserving_lines(source: str) -> str:
    """Remove `//` and `/* ... */` comments while preserving newlines and string/char literals."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_double = False
    in_single = False
    in_triple = False
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_triple:
            if source[i : i + 3] == '"""':
                while i < n and source[i] == '"':
                    out.append(" ")
                    i += 1
                in_triple = False
                continue
            out.append("\n" if ch == "\n" else " ")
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
        elif in_single:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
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
            elif source[i : i + 3] == '"""':
                in_triple = True
                out.append("   ")
                i += 3
            else:
                if ch == '"':
                    in_double = True
                elif ch == "'":
                    in_single = True
                out.append(ch)
                i += 1
    return "".join(out)


class JavaKotlinAdapter:
    """Static `package` / `import` dependency extractor for Java & Kotlin source trees."""

    name = "java_kotlin"
    extensions = (".java", ".kt", ".kts")

    def supports(self, files: list[str]) -> bool:
        return any(to_posix(f).endswith(self.extensions) for f in files)

    def extract_imports(
        self,
        repo_root: Path,
        target_files: list[str],
        all_repo_files: list[str],
    ) -> AdapterScanResult:
        jvm_targets = [to_posix(f) for f in target_files if to_posix(f).endswith(self.extensions)]
        if not jvm_targets:
            return AdapterScanResult(adapter_name=self.name, mode="skipped")

        # Build index of FQN class & package -> repo file paths
        fqn_to_file: dict[str, str] = {}
        pkg_to_files: dict[str, list[str]] = {}
        for rel in all_repo_files:
            posix = to_posix(rel)
            if not posix.endswith(self.extensions):
                continue
            full = repo_root / posix
            if not full.is_file():
                continue
            try:
                head = full.read_text(encoding="utf-8", errors="replace")[:16384]
            except OSError:
                continue
            pm = _PACKAGE_RE.search(_strip_jvm_comments_preserving_lines(head))
            if not pm:
                continue
            pkg = pm.group(1).strip()
            stem = Path(posix).stem
            fqn_to_file[f"{pkg}.{stem}"] = posix
            pkg_to_files.setdefault(pkg, []).append(posix)

        edges: list[ImportEdge] = []
        for rel in jvm_targets:
            full = repo_root / rel
            if not full.is_file():
                continue
            try:
                text = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            cleaned = _strip_jvm_comments_preserving_lines(text)
            for m in _IMPORT_RE.finditer(cleaned):
                imp = m.group(1).strip()
                lineno = cleaned.count("\n", 0, m.start(1)) + 1
                if imp.endswith(".*"):
                    pkg_name = imp[:-2]
                    seen_dirs: set[str] = set()
                    targets = list(pkg_to_files.get(pkg_name, []))
                    static_cls_target = fqn_to_file.get(pkg_name)
                    if static_cls_target and static_cls_target not in targets:
                        targets.append(static_cls_target)
                    for target_file in targets:
                        if target_file == rel:
                            continue
                        tdir = posixpath.dirname(target_file)
                        if tdir in seen_dirs:
                            continue
                        seen_dirs.add(tdir)
                        edges.append(
                            ImportEdge(
                                source_file=rel,
                                target_file=target_file,
                                line=lineno,
                                raw_import=imp,
                            )
                        )
                else:
                    target_file = fqn_to_file.get(imp)
                    if not target_file and "." in imp:
                        # Static member import (e.g. pkg.Class.METHOD) -> try parent FQN
                        target_file = fqn_to_file.get(imp.rsplit(".", 1)[0])
                    if target_file and target_file != rel:
                        edges.append(
                            ImportEdge(
                                source_file=rel,
                                target_file=target_file,
                                line=lineno,
                                raw_import=imp,
                            )
                        )

        return AdapterScanResult(
            adapter_name=self.name,
            mode="fallback",
            edges=edges,
            notes=[
                "Used static Java/Kotlin package/import scanner. For bytecode-level enforcement "
                "including same-package and reflection checks, add ArchUnit to your Maven/Gradle test suite."
            ],
        )
