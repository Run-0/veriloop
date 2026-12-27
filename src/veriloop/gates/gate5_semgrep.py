"""Gate 5: Semgrep promoted custom hard rules with graceful degradation."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from veriloop.config import PolicyBundle
from veriloop.gates.base import Finding, GateResult
from veriloop.git_utils import DiffFile, list_files_at_ref, read_file_at_ref, ref_exists, to_posix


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


def _collect_semgrep_rules(
    repo_root: Path,
    policy: PolicyBundle,
    rule_dirs: list[str],
) -> tuple[list[tuple[str, str]], str]:
    """Collect Semgrep rules honoring SEC-1 base-branch reading for established repos."""
    read_from_base = bool(policy.profile.get("review", {}).get("read_policy_from_base", True))
    use_strict_base = bool(
        read_from_base
        and policy.base_ref
        and ref_exists(repo_root, policy.base_ref)
        and policy.profile_source == "base"
    )

    rules: list[tuple[str, str]] = []
    seen: set[str] = set()
    if use_strict_base and policy.base_ref:
        for rel_dir in rule_dirs:
            for rel in list_files_at_ref(repo_root, policy.base_ref, rel_dir):
                if not (rel.endswith(".yaml") or rel.endswith(".yml")) or rel in seen:
                    continue
                content = read_file_at_ref(repo_root, policy.base_ref, rel)
                if content is not None:
                    seen.add(rel)
                    rules.append((rel, content))
        return rules, "base"

    for rel_dir in rule_dirs:
        p = repo_root / rel_dir
        if not p.is_dir():
            continue
        for rf in sorted(list(p.glob("*.yaml")) + list(p.glob("*.yml"))):
            rel = to_posix(rf.relative_to(repo_root))
            if rel in seen:
                continue
            try:
                content = rf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            seen.add(rel)
            rules.append((rel, content))
    return rules, "working_tree"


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
    rules, rule_source = _collect_semgrep_rules(repo_root, policy, rule_dirs)
    rule_rels = [rel for rel, _ in rules]

    if not rules:
        return GateResult(
            gate=gate_name,
            status="skipped",
            summary="Skipped (no custom Semgrep rules found under .veriloop/semgrep/).",
            metadata={"rule_files": [], "rule_source": rule_source},
        )

    semgrep_bin = shutil.which("semgrep")
    if not semgrep_bin:
        return GateResult(
            gate=gate_name,
            status="skipped",
            summary=(
                f"Skipped ({len(rules)} custom rule file(s) found, but `semgrep` CLI is not installed; "
                "install via `pipx install semgrep` or `brew install semgrep`)."
            ),
            metadata={"rule_files": rule_rels, "rule_source": rule_source, "semgrep_installed": False},
        )

    targets: list[str]
    if mode == "fast":
        targets = [c.path for c in changes if not c.is_deleted and (repo_root / c.path).is_file()]
        if not targets:
            return GateResult(
                gate=gate_name,
                status="pass",
                summary="No modified files to scan with Semgrep.",
                metadata={"rule_files": rule_rels, "rule_source": rule_source, "semgrep_installed": True},
            )
    else:
        targets = ["."]

    try:
        if rule_source == "base":
            with tempfile.TemporaryDirectory(prefix="veriloop-semgrep-") as tmp_dir:
                tmp_root = Path(tmp_dir)
                config_args: list[str] = []
                for rel, content in rules:
                    dest = tmp_root / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(content, encoding="utf-8", newline="\n")
                    config_args.extend(["--config", str(dest)])
                cmd = [semgrep_bin, "scan", "--json", "--quiet", "--metrics=off", *config_args, *targets]
                res = subprocess.run(
                    cmd,
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=90,
                )
        else:
            cmd = [semgrep_bin, "scan", "--json", "--quiet", "--metrics=off"]
            for rel, _ in rules:
                cmd.extend(["--config", str(repo_root / rel)])
            cmd.extend(targets)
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
            metadata={"rule_files": rule_rels, "rule_source": rule_source, "semgrep_installed": True},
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
        summary=f"Scanned with {len(rules)} Semgrep rule file(s): {errors} error(s), {warnings} warning(s).",
        metadata={"rule_files": rule_rels, "rule_source": rule_source, "semgrep_installed": True},
    )
