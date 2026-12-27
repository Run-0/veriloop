"""Gate 5: Semgrep promoted custom hard rules with graceful degradation."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from veriloop.config import PolicyBundle
from veriloop.gates.base import Finding, GateResult
from veriloop.git_utils import DiffFile, to_posix


def parse_semgrep_json(
    payload: dict[str, Any],
    policy: PolicyBundle,
    *,
    fail_on_severity: set[str],
) -> list[Finding]:
    """Convert Semgrep `--json` output into Veriloop Finding entries."""
    findings: list[Finding] = []
    for item in payload.get("results", []) or []:
        if not isinstance(item, dict):
            continue
        extra = item.get("extra") or {}
        raw_sev = str(extra.get("severity", "WARNING")).upper()
        level = "ERROR" if raw_sev in fail_on_severity else "WARNING"
        rel_path = to_posix(str(item.get("path", ".")))
        start_line = int((item.get("start") or {}).get("line", 1))
        check_id = str(item.get("check_id", "semgrep:custom-rule"))
        message = str(extra.get("message", "Semgrep rule matched.")).strip()
        fix_hint = str(extra.get("fix", "")).strip()
        remediation = (
            f"Apply suggested fix: {fix_hint}"
            if fix_hint
            else f"Refactor '{rel_path}:{start_line}' to comply with promoted Semgrep rule `{check_id}`."
        )
        findings.append(
            Finding(
                gate="gate-5-semgrep",
                rule_id=f"semgrep:{check_id}",
                level=level,
                file=rel_path,
                line=start_line,
                message=message,
                remediation_hint=remediation,
                related_docs=[".veriloop/semgrep"],
                escalate_to_signoff=(level == "WARNING"),
                owners=policy.resolve_owners(rel_path),
            )
        )
    return findings


def run_gate5(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    mode: str = "fast",
) -> GateResult:
    """Execute Gate 5 against `.veriloop/semgrep/*.yaml` rules (degrades cleanly if absent)."""
    gate_name = "gate-5-semgrep"
    sg_cfg = (policy.architecture or {}).get("semgrep", {}) or {}
    if sg_cfg.get("enabled") is False:
        return GateResult(gate=gate_name, status="skipped", summary="Skipped (disabled in architecture.yaml).")

    rule_dirs = [str(d) for d in sg_cfg.get("rule_dirs", [".veriloop/semgrep"])]
    rule_files: list[Path] = []
    for rel_dir in rule_dirs:
        p = repo_root / rel_dir
        if p.is_dir():
            rule_files.extend(sorted(p.glob("*.yaml")))
            rule_files.extend(sorted(p.glob("*.yml")))

    if not rule_files:
        return GateResult(
            gate=gate_name,
            status="skipped",
            summary="Skipped (no custom Semgrep rules found under .veriloop/semgrep/).",
        )

    semgrep_bin = shutil.which("semgrep")
    if not semgrep_bin:
        return GateResult(
            gate=gate_name,
            status="skipped",
            summary=(
                f"Skipped ({len(rule_files)} custom rule file(s) found, but `semgrep` CLI is not installed; "
                "install via `pipx install semgrep` or `brew install semgrep`)."
            ),
            metadata={"rule_files": [to_posix(r.relative_to(repo_root)) for r in rule_files], "semgrep_installed": False},
        )

    targets: list[str]
    if mode == "fast":
        targets = [c.path for c in changes if not c.is_deleted and (repo_root / c.path).is_file()]
        if not targets:
            return GateResult(gate=gate_name, status="pass", summary="No modified files to scan with Semgrep.")
    else:
        targets = ["."]

    cmd: list[str] = [semgrep_bin, "scan", "--json", "--quiet", "--metrics=off"]
    for rf in rule_files:
        cmd.extend(["--config", str(rf)])
    cmd.extend(targets)

    try:
        res = subprocess.run(
            cmd,
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        payload = json.loads(res.stdout) if res.stdout.strip() else {}
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return GateResult(
            gate=gate_name,
            status="skipped",
            summary=f"Skipped (Semgrep execution failed gracefully: {exc}).",
        )

    fail_sevs = {str(s).upper() for s in sg_cfg.get("fail_on_severity", ["ERROR"])}
    findings = parse_semgrep_json(payload, policy, fail_on_severity=fail_sevs)
    errors = sum(1 for f in findings if f.level == "ERROR")
    warnings = sum(1 for f in findings if f.level == "WARNING")
    status = "fail" if errors else ("warn" if warnings else "pass")
    return GateResult(
        gate=gate_name,
        status=status,
        findings=findings,
        summary=f"Scanned with {len(rule_files)} Semgrep rule file(s): {errors} error(s), {warnings} warning(s).",
        metadata={"rule_files": [to_posix(r.relative_to(repo_root)) for r in rule_files], "semgrep_installed": True},
    )
