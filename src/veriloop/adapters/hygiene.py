"""Optional pluggable language dead-code / unused-dependency adapters (SEC-1 safe).

Built-in allowlisted adapters:
- `ruff`: Python unused imports/variables (`ruff check --output-format json --select F401,F841,F811`)
- `vulture`: Python dead code (`vulture --min-confidence 80`)
- `knip`: JS/TS unused files, exports, types & dependencies (`knip --reporter json`)
- `mvn-dep-analyze`: Java unused declared / used undeclared Maven dependencies (`mvn -B -q dependency:analyze`)

All tools resolve binaries strictly from system `PATH` (`shutil.which`) and execute with
`shell=False` and bounded timeouts, degrading gracefully when not installed.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from veriloop.git_utils import to_posix


@dataclass(frozen=True)
class HygieneIssue:
    """Normalized issue emitted by an optional language hygiene tool."""

    tool: str
    code: str
    file: str
    line: int
    message: str
    remediation_hint: str
    level: str = "WARNING"


class HygieneAdapter(ABC):
    """Base interface for pluggable dead-code / unused-dependency adapters."""

    name: str
    binary: str
    default_run_in_fast: bool = False
    supported_extensions: tuple[str, ...] = ()

    def find_binary(self) -> str | None:
        return shutil.which(self.binary)

    @abstractmethod
    def build_command(
        self,
        binary_path: str,
        repo_root: Path,
        targets: list[str],
        extra_args: list[str],
    ) -> list[str]:
        """Build a `shell=False` argv list."""

    @abstractmethod
    def parse_output(
        self,
        repo_root: Path,
        work_dir: Path,
        stdout: str,
        stderr: str,
        returncode: int,
        level: str,
    ) -> list[HygieneIssue]:
        """Parse tool stdout/stderr into normalized `HygieneIssue` entries."""

    def run(
        self,
        repo_root: Path,
        targets: list[str],
        *,
        level: str = "WARNING",
        extra_args: list[str] | None = None,
        timeout_sec: int = 60,
        cwd: str | None = None,
    ) -> tuple[list[HygieneIssue], str | None]:
        binary_path = self.find_binary()
        if not binary_path:
            return [], f"{self.name} skipped (`{self.binary}` CLI not installed)"

        repo_resolved = repo_root.resolve()
        if cwd:
            work_dir = (repo_resolved / cwd).resolve()
            if not work_dir.is_relative_to(repo_resolved) or not work_dir.is_dir():
                return [], f"{self.name} skipped (invalid cwd `{cwd}`)"
        else:
            work_dir = repo_resolved

        cmd = self.build_command(binary_path, repo_resolved, targets, list(extra_args or []))
        try:
            proc = subprocess.run(
                cmd,
                cwd=work_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(1, int(timeout_sec)),
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return [], f"{self.name} skipped gracefully ({exc})"

        issues = self.parse_output(
            repo_resolved, work_dir, proc.stdout or "", proc.stderr or "", proc.returncode, level
        )
        return issues, f"{self.name} ({len(issues)} issue(s))"


def _rel_to_repo(repo_root: Path, work_dir: Path, raw_path: str) -> str:
    p = Path(raw_path)
    full = p.resolve() if p.is_absolute() else (work_dir / p).resolve()
    try:
        return to_posix(full.relative_to(repo_root.resolve()))
    except ValueError:
        return to_posix(raw_path)


class RuffHygieneAdapter(HygieneAdapter):
    name = "ruff"
    binary = "ruff"
    default_run_in_fast = True
    supported_extensions = (".py",)

    def build_command(
        self,
        binary_path: str,
        repo_root: Path,
        targets: list[str],
        extra_args: list[str],
    ) -> list[str]:
        has_select = any(a == "--select" or a.startswith("--select=") for a in extra_args)
        cmd = [binary_path, "check", "--output-format", "json"]
        if not has_select:
            cmd.extend(["--select", "F401,F841,F811"])
        cmd.extend(extra_args)
        cmd.extend(targets if targets else ["."])
        return cmd

    def parse_output(
        self,
        repo_root: Path,
        work_dir: Path,
        stdout: str,
        stderr: str,
        returncode: int,
        level: str,
    ) -> list[HygieneIssue]:
        if not stdout.strip():
            return []
        try:
            payload = json.loads(stdout)
        except ValueError:
            return []
        if not isinstance(payload, list):
            return []
        issues: list[HygieneIssue] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "ruff")
            msg = str(item.get("message") or "Unused symbol detected by ruff.").strip()
            rel = _rel_to_repo(repo_root, work_dir, str(item.get("filename") or "."))
            loc = item.get("location") or {}
            line = max(1, int(loc.get("row", 1))) if isinstance(loc, dict) else 1
            issues.append(
                HygieneIssue(
                    tool=self.name,
                    code=code,
                    file=rel,
                    line=line,
                    message=f"[ruff:{code}] {msg}",
                    remediation_hint=f"Remove or use the flagged symbol in '{rel}:{line}'.",
                    level=level,
                )
            )
        return issues


_VULTURE_LINE_RE = re.compile(r"^(.+?):(\d+):\s+(.+)$")


class VultureHygieneAdapter(HygieneAdapter):
    name = "vulture"
    binary = "vulture"
    default_run_in_fast = False
    supported_extensions = (".py",)

    def build_command(
        self,
        binary_path: str,
        repo_root: Path,
        targets: list[str],
        extra_args: list[str],
    ) -> list[str]:
        has_conf = any(a.startswith("--min-confidence") for a in extra_args)
        cmd = [binary_path]
        if not has_conf:
            cmd.extend(["--min-confidence", "80"])
        cmd.extend(extra_args)
        cmd.extend(targets if targets else ["."])
        return cmd

    def parse_output(
        self,
        repo_root: Path,
        work_dir: Path,
        stdout: str,
        stderr: str,
        returncode: int,
        level: str,
    ) -> list[HygieneIssue]:
        issues: list[HygieneIssue] = []
        for raw in stdout.splitlines():
            m = _VULTURE_LINE_RE.match(raw.strip())
            if not m:
                continue
            rel = _rel_to_repo(repo_root, work_dir, m.group(1))
            line = max(1, int(m.group(2)))
            msg = m.group(3).strip()
            issues.append(
                HygieneIssue(
                    tool=self.name,
                    code="unused-code",
                    file=rel,
                    line=line,
                    message=f"[vulture] {msg}",
                    remediation_hint=f"Remove dead code or confirm dynamic usage in '{rel}:{line}'.",
                    level=level,
                )
            )
        return issues


class KnipHygieneAdapter(HygieneAdapter):
    name = "knip"
    binary = "knip"
    default_run_in_fast = False
    supported_extensions = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte")

    def build_command(
        self,
        binary_path: str,
        repo_root: Path,
        targets: list[str],
        extra_args: list[str],
    ) -> list[str]:
        return [binary_path, "--reporter", "json", "--no-progress", *extra_args]

    def parse_output(
        self,
        repo_root: Path,
        work_dir: Path,
        stdout: str,
        stderr: str,
        returncode: int,
        level: str,
    ) -> list[HygieneIssue]:
        if not stdout.strip():
            return []
        try:
            payload = json.loads(stdout)
        except ValueError:
            return []
        if not isinstance(payload, dict):
            return []
        issues: list[HygieneIssue] = []

        for unused_file in payload.get("files") or []:
            rel = _rel_to_repo(repo_root, work_dir, str(unused_file))
            issues.append(
                HygieneIssue(
                    tool=self.name,
                    code="unused-file",
                    file=rel,
                    line=1,
                    message=f"[knip] Unused file '{rel}'.",
                    remediation_hint=f"Delete dead file '{rel}' or wire it into an entry point.",
                    level=level,
                )
            )

        for entry in payload.get("issues") or []:
            if not isinstance(entry, dict):
                continue
            rel = _rel_to_repo(repo_root, work_dir, str(entry.get("file") or "package.json"))
            for bucket, code in (
                ("dependencies", "unused-dependency"),
                ("devDependencies", "unused-dev-dependency"),
                ("unlisted", "unlisted-dependency"),
                ("exports", "unused-export"),
                ("types", "unused-type"),
            ):
                items = entry.get(bucket) or []
                if not isinstance(items, list):
                    continue
                for item in items:
                    if isinstance(item, dict):
                        name = str(item.get("name") or item.get("symbol") or "unknown")
                        line = max(1, int(item.get("line", 1)))
                    else:
                        name = str(item)
                        line = 1
                    issues.append(
                        HygieneIssue(
                            tool=self.name,
                            code=code,
                            file=rel,
                            line=line,
                            message=f"[knip:{code}] `{name}` in '{rel}'.",
                            remediation_hint=f"Remove or clean up `{name}` ({code}) in '{rel}'.",
                            level=level,
                        )
                    )
        return issues


_MVN_COORD_RE = re.compile(r"^\s*(?:\[[A-Z]+\]\s*)?([A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+(?::[^\s]+)+)\s*$")


class MavenDepAnalyzeAdapter(HygieneAdapter):
    name = "mvn-dep-analyze"
    binary = "mvn"
    default_run_in_fast = False
    supported_extensions = (".java", ".kt", ".kts")

    def build_command(
        self,
        binary_path: str,
        repo_root: Path,
        targets: list[str],
        extra_args: list[str],
    ) -> list[str]:
        return [binary_path, "-B", "dependency:analyze", *extra_args]

    def parse_output(
        self,
        repo_root: Path,
        work_dir: Path,
        stdout: str,
        stderr: str,
        returncode: int,
        level: str,
    ) -> list[HygieneIssue]:
        pom_rel = _rel_to_repo(repo_root, work_dir, "pom.xml")
        issues: list[HygieneIssue] = []
        section: str | None = None
        for raw in (stdout + "\n" + stderr).splitlines():
            line = raw.strip()
            if "Unused declared dependencies found:" in line:
                section = "unused-declared-dependency"
                continue
            if "Used undeclared dependencies found:" in line:
                section = "used-undeclared-dependency"
                continue
            if not section:
                continue
            if not line or line.startswith("[INFO]") or "BUILD " in line:
                section = None
                continue
            m = _MVN_COORD_RE.match(line)
            if m:
                coord = m.group(1)
                issues.append(
                    HygieneIssue(
                        tool=self.name,
                        code=section,
                        file=pom_rel,
                        line=1,
                        message=f"[mvn-dep-analyze:{section}] `{coord}`.",
                        remediation_hint=(
                            f"Review `{coord}` in '{pom_rel}' and remove unused dependencies or declare direct ones."
                        ),
                        level=level,
                    )
                )
        return issues


_HYGIENE_REGISTRY: dict[str, HygieneAdapter] = {
    adapter.name: adapter
    for adapter in (
        RuffHygieneAdapter(),
        VultureHygieneAdapter(),
        KnipHygieneAdapter(),
        MavenDepAnalyzeAdapter(),
    )
}


def get_hygiene_adapter(name: str) -> HygieneAdapter | None:
    return _HYGIENE_REGISTRY.get(name.strip().lower())


def list_hygiene_adapters() -> list[str]:
    return sorted(_HYGIENE_REGISTRY)


def register_hygiene_adapter(adapter: HygieneAdapter) -> None:
    _HYGIENE_REGISTRY[adapter.name.strip().lower()] = adapter
