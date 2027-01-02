"""Gate 5: Semgrep promoted custom hard rules with graceful degradation."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from veriloop.adapters.hygiene import get_hygiene_adapter
from veriloop.config import PolicyBundle, match_any_glob
from veriloop.gates.base import Finding, GateResult
from veriloop.gates.pattern_engine import run_pattern_engine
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
                gate="gate-5-rules",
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
    read_from_base = policy.profile_cfg.review.read_policy_from_base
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


def _run_semgrep_leg(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    mode: str,
) -> tuple[list[Finding], dict[str, Any], str | None]:
    """Run optional Semgrep custom rules; return `(findings, metadata, status_note)`."""
    sg_cfg = (policy.architecture or {}).get("semgrep", {}) or {}
    if sg_cfg.get("enabled") is False:
        return [], {"semgrep_enabled": False, "rule_files": []}, None

    rule_dirs = [str(d) for d in sg_cfg.get("rule_dirs", [".veriloop/semgrep"])]
    rules, rule_source = _collect_semgrep_rules(repo_root, policy, rule_dirs)
    rule_rels = [rel for rel, _ in rules]
    if not rules:
        return [], {"rule_files": [], "rule_source": rule_source}, None

    semgrep_bin = shutil.which("semgrep")
    if not semgrep_bin:
        return (
            [],
            {"rule_files": rule_rels, "rule_source": rule_source, "semgrep_installed": False},
            f"{len(rules)} Semgrep rule file(s) skipped (`semgrep` CLI not installed)",
        )

    if mode == "fast":
        targets = [c.path for c in changes if not c.is_deleted and (repo_root / c.path).is_file()]
        if not targets:
            return (
                [],
                {"rule_files": rule_rels, "rule_source": rule_source, "semgrep_installed": True},
                f"{len(rules)} Semgrep rule file(s) (0 modified files)",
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
        return (
            [],
            {"rule_files": rule_rels, "rule_source": rule_source, "semgrep_installed": True},
            f"Semgrep skipped gracefully ({exc})",
        )

    fail_sevs = {str(s).upper() for s in sg_cfg.get("fail_on_severity", ["ERROR"])}
    findings = parse_semgrep_json(payload, policy, fail_on_severity=fail_sevs)
    return (
        findings,
        {"rule_files": rule_rels, "rule_source": rule_source, "semgrep_installed": True},
        f"{len(rules)} Semgrep rule file(s)",
    )


def _run_hygiene_leg(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    mode: str,
) -> tuple[list[Finding], dict[str, Any], list[str], list[str]]:
    """Run opt-in language dead-code / unused-dependency adapters with graceful degradation."""
    ht_cfg = (policy.architecture or {}).get("hygiene_tools") or {}
    if not isinstance(ht_cfg, dict) or ht_cfg.get("enabled") is not True:
        return [], {"hygiene_tools_enabled": False, "hygiene_tools_ran": []}, [], []

    raw_tools = ht_cfg.get("tools") or []
    if not isinstance(raw_tools, list) or not raw_tools:
        return [], {"hygiene_tools_enabled": True, "hygiene_tools_ran": []}, [], []

    default_timeout = int(ht_cfg.get("timeout_sec") or 60)
    findings: list[Finding] = []
    notes: list[str] = []
    warnings: list[str] = []
    ran_tools: list[str] = []

    for entry in raw_tools:
        if isinstance(entry, str):
            t_name = entry.strip()
            t_cfg: dict[str, Any] = {}
        elif isinstance(entry, dict):
            if entry.get("enabled") is False:
                continue
            t_name = str(entry.get("name") or "").strip()
            t_cfg = entry
        else:
            continue

        if not t_name:
            continue
        adapter = get_hygiene_adapter(t_name)
        if adapter is None:
            warnings.append(f"hygiene_tools: unknown tool adapter '{t_name}' (ignored).")
            continue

        run_in_fast = (
            bool(t_cfg["run_in_fast"])
            if "run_in_fast" in t_cfg and t_cfg["run_in_fast"] is not None
            else adapter.default_run_in_fast
        )
        if mode == "fast" and not run_in_fast:
            notes.append(f"{adapter.name} deferred to --full")
            continue

        raw_lvl = str(t_cfg.get("level") or "WARNING").upper().strip()
        level = raw_lvl if raw_lvl in ("ERROR", "WARNING") else "WARNING"
        extra_args = [str(a) for a in (t_cfg.get("args") or []) if str(a).strip()]
        timeout_sec = int(t_cfg.get("timeout_sec") or default_timeout)
        cwd = str(t_cfg["cwd"]).strip() if t_cfg.get("cwd") else None
        inc_paths = [str(p) for p in (t_cfg.get("paths") or []) if str(p).strip()]
        exc_paths = [str(p) for p in (t_cfg.get("exclude_paths") or []) if str(p).strip()]

        if mode == "fast":
            targets = [
                to_posix(c.path)
                for c in changes
                if not c.is_deleted
                and (repo_root / c.path).is_file()
                and (not adapter.supported_extensions or Path(c.path).suffix.lower() in adapter.supported_extensions)
                and (not inc_paths or match_any_glob(c.path, inc_paths))
                and (not exc_paths or not match_any_glob(c.path, exc_paths))
            ]
            if not targets:
                continue
        else:
            targets = inc_paths if inc_paths else []

        issues, note = adapter.run(
            repo_root,
            targets,
            level=level,
            extra_args=extra_args,
            timeout_sec=timeout_sec,
            cwd=cwd,
        )
        ran_tools.append(adapter.name)
        if note:
            notes.append(note)
        for iss in issues:
            if exc_paths and match_any_glob(iss.file, exc_paths):
                continue
            findings.append(
                Finding(
                    gate="gate-5-rules",
                    rule_id=f"hygiene:{iss.tool}:{iss.code}",
                    level=iss.level,
                    file=iss.file,
                    line=iss.line,
                    message=iss.message,
                    remediation_hint=iss.remediation_hint,
                    related_docs=[".veriloop/arch/architecture.yaml"],
                    escalate_to_signoff=(iss.level == "WARNING"),
                    owners=policy.resolve_owners(iss.file),
                )
            )

    return (
        findings,
        {"hygiene_tools_enabled": True, "hygiene_tools_ran": ran_tools, "hygiene_notes": notes},
        notes,
        warnings,
    )


def run_gate5(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    mode: str = "fast",
    all_files: list[str] | None = None,
) -> GateResult:
    """Execute Gate 5 (`gate-5-rules`): native zero-dep pattern rules + optional Semgrep & hygiene adapters."""
    gate_name = "gate-5-rules"

    pattern_findings, pattern_meta, pattern_warnings = run_pattern_engine(
        repo_root, policy, changes, mode=mode, all_files=all_files
    )
    semgrep_findings, semgrep_meta, semgrep_note = _run_semgrep_leg(
        repo_root, policy, changes, mode=mode
    )
    hygiene_findings, hygiene_meta, hygiene_notes, hygiene_warnings = _run_hygiene_leg(
        repo_root, policy, changes, mode=mode
    )

    pending_cnt = int(pattern_meta.get("pending_working_tree_rule_files", 0))
    pending_suffix = f" (+{pending_cnt} pending rule file(s) in working tree)" if pending_cnt > 0 else ""

    has_patterns = int(pattern_meta.get("pattern_rule_count", 0)) > 0 or bool(
        pattern_meta.get("pattern_rule_files")
    )
    has_semgrep = bool(semgrep_meta.get("rule_files"))
    has_hygiene = bool(hygiene_meta.get("hygiene_tools_ran")) or bool(hygiene_notes)

    combined_meta: dict[str, Any] = {
        **semgrep_meta,
        **pattern_meta,
        **hygiene_meta,
        "config_warnings": pattern_warnings + hygiene_warnings,
    }

    if not has_patterns and not has_semgrep and not has_hygiene:
        return GateResult(
            gate=gate_name,
            status="skipped",
            summary=f"Skipped (no pattern, Semgrep, or hygiene rules configured).{pending_suffix}",
            metadata=combined_meta,
        )

    if not has_patterns and not has_hygiene and semgrep_meta.get("semgrep_installed") is False:
        return GateResult(
            gate=gate_name,
            status="skipped",
            summary=(
                f"Skipped ({len(semgrep_meta.get('rule_files', []))} custom Semgrep rule file(s) found, "
                f"but `semgrep` CLI is not installed; install via `pipx install semgrep` or `brew install semgrep`)."
                f"{pending_suffix}"
            ),
            metadata=combined_meta,
        )

    all_findings = pattern_findings + semgrep_findings + hygiene_findings
    errors = sum(1 for f in all_findings if f.level == "ERROR")
    warnings = sum(1 for f in all_findings if f.level == "WARNING")
    status = "fail" if errors else ("warn" if warnings else "pass")

    parts: list[str] = []
    if has_patterns:
        parts.append(
            f"{pattern_meta['pattern_rule_count']} native pattern rule(s) "
            f"from {len(pattern_meta['pattern_rule_files'])} file(s)"
        )
    if semgrep_note:
        parts.append(semgrep_note)
    parts.extend(hygiene_notes)
    engine_desc = " + ".join(parts) if parts else "rules"
    return GateResult(
        gate=gate_name,
        status=status,
        findings=all_findings,
        summary=f"Scanned with {engine_desc}: {errors} error(s), {warnings} warning(s).{pending_suffix}",
        metadata=combined_meta,
    )
