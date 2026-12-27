"""Guardrail runner orchestrating Gates 1-5, optional --test-cmd, and report serialization."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

from veriloop.config import REPORTS_DIR_REL, load_policy
from veriloop.gates.base import CheckReport, GateResult
from veriloop.gates.gate1_arch import run_gate1
from veriloop.gates.gate2_integrity import run_gate2
from veriloop.gates.gate3_scope import run_gate3
from veriloop.gates.gate4_contract import run_gate4
from veriloop.git_utils import (
    collect_changes,
    find_repo_root,
    list_tracked_and_untracked_files,
    resolve_base_ref,
)


def _run_test_command(repo_root: Path, command: str) -> dict[str, Any]:
    start = time.monotonic()
    res = subprocess.run(
        command,
        cwd=repo_root,
        shell=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = round(time.monotonic() - start, 2)
    stdout_lines = [ln for ln in res.stdout.splitlines() if ln.strip()]
    stderr_lines = [ln for ln in res.stderr.splitlines() if ln.strip()]
    return {
        "command": command,
        "exit_code": res.returncode,
        "passed": res.returncode == 0,
        "duration_sec": elapsed,
        "summary_line": stdout_lines[-1] if stdout_lines else (stderr_lines[-1] if stderr_lines else ""),
        "stdout_tail": stdout_lines[-15:],
        "stderr_tail": stderr_lines[-10:],
    }


def run_check(
    repo_root: Path | None = None,
    *,
    mode: str = "fast",
    base: str | None = None,
    test_cmd: str | None = None,
    sarif_path: Path | None = None,
    json_path: Path | None = None,
    write_default_report: bool = True,
) -> CheckReport:
    """Run all guardrail gates and emit structured JSON/SARIF reports."""
    root = find_repo_root(repo_root)

    # First read local profile to get default configured base_branch if `--base` omitted
    prelim_policy = load_policy(root, base_ref=None)
    configured_base = str(prelim_policy.profile.get("base_branch", "main"))
    resolved_base = resolve_base_ref(root, explicit_base=base, configured_base=configured_base)

    changes = collect_changes(root, resolved_base)
    changed_paths = {c.path for c in changes}
    policy = load_policy(root, base_ref=resolved_base, changed_paths=changed_paths)
    all_files = list_tracked_and_untracked_files(root)

    g1 = run_gate1(root, policy, changes, mode=mode, all_files=all_files)
    g2 = run_gate2(root, policy, changes, base_ref=resolved_base)
    g3 = run_gate3(root, policy, changes, base_ref=resolved_base)
    g4, contract_pairs = run_gate4(root, policy, changes, all_files=all_files)
    g5 = GateResult(
        gate="gate-5-semgrep",
        status="skipped",
        summary="Skipped (Semgrep runner activates in Phase 2 when .veriloop/semgrep/*.yaml rules exist).",
    )

    test_summary = _run_test_command(root, test_cmd) if test_cmd else None

    report = CheckReport(
        tier=policy.tier,
        mode=mode,
        base_ref=resolved_base,
        base_sha=policy.base_sha,
        policy_source=policy.policy_source,
        policy_modified_in_diff=policy.policy_modified_in_diff,
        changed_files=sorted(changed_paths),
        gates=[g1, g2, g3, g4, g5],
        contract_pairs=contract_pairs,
        test_run_summary=test_summary,
    )

    report_payload = json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
    if write_default_report:
        default_out = root / REPORTS_DIR_REL / "guardrail-latest.json"
        default_out.parent.mkdir(parents=True, exist_ok=True)
        default_out.write_text(report_payload + "\n", encoding="utf-8", newline="\n")

    if json_path:
        target = json_path if json_path.is_absolute() else (root / json_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(report_payload + "\n", encoding="utf-8", newline="\n")

    if sarif_path:
        target = sarif_path if sarif_path.is_absolute() else (root / sarif_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(report.to_sarif(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    return report
