"""Guardrail runner orchestrating Gates 1-5, optional --test-cmd, and report serialization."""

from __future__ import annotations

import json
import os
import signal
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
from veriloop.gates.gate5_semgrep import run_gate5
from veriloop.git_utils import (
    collect_changes,
    find_repo_root,
    list_tracked_and_untracked_files,
    resolve_base_ref,
)


def _decode_stream_output(raw: str | bytes | None) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return raw


def _resolve_test_timeout(explicit: int | None, policy_loop_cfg: dict[str, Any] | None) -> int:
    if explicit is not None and explicit > 0:
        return explicit
    env_raw = os.environ.get("VERILOOP_TEST_TIMEOUT", "").strip()
    if env_raw:
        try:
            env_val = int(env_raw)
            if env_val > 0:
                return env_val
        except ValueError:
            pass
    try:
        cfg_val = int((policy_loop_cfg or {}).get("test_cmd_timeout_sec", 600))
        if cfg_val > 0:
            return cfg_val
    except (TypeError, ValueError):
        pass
    return 600


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _run_test_command(
    repo_root: Path,
    command: str,
    *,
    timeout_sec: int = 600,
) -> dict[str, Any]:
    start = time.monotonic()
    popen_kwargs: dict[str, Any] = {
        "cwd": repo_root,
        "shell": True,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(command, **popen_kwargs)
    try:
        stdout_raw, stderr_raw = proc.communicate(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        _terminate_process_tree(proc)
        try:
            stdout_raw, stderr_raw = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            stdout_raw, stderr_raw = "", ""
        elapsed = round(time.monotonic() - start, 2)
        stdout_lines = [ln for ln in _decode_stream_output(stdout_raw).splitlines() if ln.strip()]
        stderr_lines = [ln for ln in _decode_stream_output(stderr_raw).splitlines() if ln.strip()]
        return {
            "command": command,
            "exit_code": 124,
            "passed": False,
            "timed_out": True,
            "timeout_sec": timeout_sec,
            "duration_sec": elapsed,
            "summary_line": f"Test command timed out after {timeout_sec}s.",
            "stdout_tail": stdout_lines[-15:],
            "stderr_tail": stderr_lines[-10:],
        }

    elapsed = round(time.monotonic() - start, 2)
    stdout_lines = [ln for ln in _decode_stream_output(stdout_raw).splitlines() if ln.strip()]
    stderr_lines = [ln for ln in _decode_stream_output(stderr_raw).splitlines() if ln.strip()]
    return {
        "command": command,
        "exit_code": proc.returncode,
        "passed": proc.returncode == 0,
        "timed_out": False,
        "timeout_sec": timeout_sec,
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
    test_timeout: int | None = None,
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
    g5 = run_gate5(root, policy, changes, mode=mode)

    effective_timeout = _resolve_test_timeout(test_timeout, policy.profile.get("loop"))
    test_summary = _run_test_command(root, test_cmd, timeout_sec=effective_timeout) if test_cmd else None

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
