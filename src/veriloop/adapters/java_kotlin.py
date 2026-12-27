"""Java / Kotlin static package & import scanner (ADP-5).

Note: ArchUnit runs inside JVM JUnit test suites rather than as a standalone CLI;
for deep JVM bytecode enforcement, pair this static scanner with the ArchUnit
build-test template (`templates/archunit-guide.md.tpl`) via `--test-cmd`.
"""

from __future__ import annotations

import re
from pathlib import Path

from veriloop.adapters.base import AdapterScanResult, ImportEdge
from veriloop.git_utils import to_posix

_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;?", re.MULTILINE)
_IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?([A-Za-z0-9_.*]+)\s*;?", re.MULTILINE)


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
                head = full.read_text(encoding="utf-8", errors="replace")[:4096]
            except OSError:
                continue
            pm = _PACKAGE_RE.search(head)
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
            for m in _IMPORT_RE.finditer(text):
                imp = m.group(1).strip()
                lineno = text.count("\n", 0, m.start(1)) + 1
                if imp.endswith(".*"):
                    pkg_name = imp[:-2]
                    for target_file in pkg_to_files.get(pkg_name, [])[:1]:
                        if target_file != rel:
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
