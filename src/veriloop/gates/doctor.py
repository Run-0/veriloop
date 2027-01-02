"""Deterministic self-check (`veriloop doctor`) to detect config, rule, and doc drift."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from veriloop import __version__
from veriloop.config import load_policy, match_any_glob, match_glob
from veriloop.constants import (
    ARCH_REL_PATH,
    CONFIG_DIR,
    DISMISSED_REL_PATH,
    PROFILE_REL_PATH,
    RULES_INDEX_REL_PATH,
)
from veriloop.gates.base import Finding
from veriloop.gates.gate6_docs import (
    DEFAULT_AGENTS_MAX_BYTES,
    DEFAULT_AGENTS_MAX_LINES,
    DEFAULT_DOC_CHECK_PATHS,
    DEFAULT_DOC_IGNORE_PATHS,
    normalize_backtick_mode,
    scan_docs_hygiene,
)
from veriloop.gates.pattern_engine import (
    collect_pattern_rule_sources,
    parse_pattern_sources,
)
from veriloop.git_utils import find_repo_root, list_tracked_and_untracked_files, to_posix

DEFAULT_RULE_DOC_MAX_LINES = 150
DEFAULT_RULE_DOC_MAX_BYTES = 8192

_FRONTMATTER_RE = re.compile(r"\A---\s*\n([\s\S]*?)\n---\s*(?:\n|$)")
_CARD_BULLET_META_RE = re.compile(r"^-\s+\*\*(Applies To|Affects)\*\*:\s*(.+)$", re.IGNORECASE)


@dataclass
class DoctorReport:
    """Structured report emitted by `veriloop doctor`."""

    repo_root: str
    strict: bool
    findings: list[Finding] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    generated_at: str = field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc).isoformat()
    )

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.level == "ERROR")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.level == "WARNING")

    @property
    def exit_code(self) -> int:
        if self.error_count > 0:
            return 1
        if self.strict and self.warning_count > 0:
            return 1
        return 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "tool": "veriloop-doctor",
            "tool_version": __version__,
            "generated_at": self.generated_at,
            "strict": self.strict,
            "summary": {
                "errors": self.error_count,
                "warnings": self.warning_count,
                "exit_code": self.exit_code,
            },
            "metrics": self.metrics,
            "findings": [f.to_dict() for f in self.findings],
        }

    def format_terminal(self) -> str:
        status = "PASS" if self.exit_code == 0 else "FAIL"
        lines: list[str] = [
            f"veriloop doctor | status={status} | strict={self.strict} | "
            f"errors={self.error_count} warnings={self.warning_count}"
        ]
        lines.append("-" * 72)
        if not self.findings:
            lines.append("All .veriloop configs, pattern rules, dismissals, and docs are healthy.")
        else:
            for f in self.findings:
                loc = f"{f.file}:{f.line}" if f.line else f.file
                lines.append(f"  - [{f.level}] {f.rule_id} @ {loc}")
                lines.append(f"      {f.message}")
                lines.append(f"      Hint: {f.remediation_hint}")
        lines.append("-" * 72)
        lines.append(
            f"Doctor result: {self.error_count} error(s), {self.warning_count} warning(s) "
            f"| exit_code={self.exit_code}"
        )
        return "\n".join(lines)


def _extract_card_globs(text: str) -> list[str]:
    """Extract `applies_to` / `affects` path globs from pitfall or ADR markdown cards."""
    globs: list[str] = []
    fm = _FRONTMATTER_RE.match(text)
    if fm:
        try:
            meta = yaml.safe_load(fm.group(1))
        except yaml.YAMLError:
            meta = None
        if isinstance(meta, dict):
            for key in ("applies_to", "affects"):
                val = meta.get(key)
                if isinstance(val, str) and val.strip():
                    globs.append(val.strip())
                elif isinstance(val, list):
                    for item in val:
                        s = str(item).strip()
                        if s:
                            globs.append(s)
    for line in text.splitlines()[:40]:
        m = _CARD_BULLET_META_RE.match(line.strip())
        if not m:
            continue
        raw = m.group(2).strip()
        for part in raw.split(","):
            tok = part.strip().strip("` ")
            if tok and tok != "*":
                globs.append(tok)
    return [g for g in globs if g and g != "*"]


def _glob_matches_any_repo_file(pat: str, repo_files: list[str], repo_root: Path) -> bool:
    posix_pat = to_posix(pat)
    if any(match_glob(f, posix_pat) for f in repo_files):
        return True
    # Also accept exact existing directory or file even if gitignored/empty
    if not any(ch in posix_pat for ch in "*?[{"):
        if (repo_root / posix_pat).exists():
            return True
    return False


def _read_text_if_small(path: Path, max_bytes: int = 512 * 1024) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > max_bytes:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    return raw.decode("utf-8", errors="replace")


def run_doctor(
    repo_root: Path | None = None,
    *,
    strict: bool = False,
) -> DoctorReport:
    """Run deterministic self-checks across .veriloop configs, rules, dismissals, and docs."""
    root = find_repo_root(repo_root)
    policy = load_policy(root, base_ref=None)
    repo_files = list_tracked_and_untracked_files(root)
    findings: list[Finding] = []
    gate_name = "doctor"

    # 1. Surface schema/config warnings from profile.yaml, architecture.yaml, _index.yaml
    for cw in policy.config_warnings:
        target_file = cw.split(":", 1)[0] if ":" in cw else PROFILE_REL_PATH
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="doctor:config-warning",
                level="WARNING",
                file=target_file,
                line=1,
                message=cw,
                remediation_hint="Fix the invalid key or value in the referenced configuration file.",
            )
        )

    # 2. Check profile.yaml codeowners_path (when explicitly declared or tier == "team")
    local_profile_path = root / PROFILE_REL_PATH
    explicit_codeowners: str | None = None
    if local_profile_path.is_file():
        try:
            raw_prof = yaml.safe_load(local_profile_path.read_text(encoding="utf-8", errors="replace"))
        except yaml.YAMLError:
            raw_prof = None
        if isinstance(raw_prof, dict) and isinstance(raw_prof.get("team"), dict):
            co = raw_prof["team"].get("codeowners_path")
            if isinstance(co, str) and co.strip():
                explicit_codeowners = to_posix(co.strip())

    codeowners_to_check = explicit_codeowners or (
        to_posix(policy.profile_cfg.team.codeowners_path) if policy.tier == "team" else None
    )
    if codeowners_to_check and not (root / codeowners_to_check).is_file():
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="doctor:dead-codeowners-path",
                level="ERROR",
                file=PROFILE_REL_PATH,
                line=1,
                message=f"`team.codeowners_path` points to missing file '{codeowners_to_check}'.",
                remediation_hint=(
                    f"Create '{codeowners_to_check}', update `team.codeowners_path`, or remove it "
                    "from `.veriloop/profile.yaml` if CODEOWNERS routing is not used."
                ),
            )
        )

    # 3. Check architecture.yaml dead paths / globs
    arch = policy.architecture or {}
    if isinstance(arch, dict):
        for mod in arch.get("modules") or []:
            if not isinstance(mod, dict):
                continue
            mod_name = str(mod.get("name") or "unnamed")
            for pat in mod.get("paths") or []:
                pat_s = str(pat).strip()
                if pat_s and not _glob_matches_any_repo_file(pat_s, repo_files, root):
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="doctor:dead-module-glob",
                            level="ERROR",
                            file=ARCH_REL_PATH,
                            line=1,
                            message=f"Module '{mod_name}' path glob `{pat_s}` matches 0 files in the repository.",
                            remediation_hint=(
                                f"Update or remove dead glob `{pat_s}` under module '{mod_name}' in `{ARCH_REL_PATH}`."
                            ),
                        )
                    )
            adr_ref = mod.get("adr")
            adr_refs = [adr_ref] if isinstance(adr_ref, str) else (adr_ref if isinstance(adr_ref, list) else [])
            for ar in adr_refs:
                ar_s = to_posix(str(ar).strip())
                if ar_s and not (root / ar_s).exists():
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="doctor:dead-adr-ref",
                            level="ERROR",
                            file=ARCH_REL_PATH,
                            line=1,
                            message=f"Module '{mod_name}' references missing ADR '{ar_s}'.",
                            remediation_hint=f"Fix or remove missing ADR reference '{ar_s}' in `{ARCH_REL_PATH}`.",
                        )
                    )

        for grp in arch.get("contract_groups") or []:
            if not isinstance(grp, dict):
                continue
            gname = str(grp.get("name") or "unnamed")
            for pat in grp.get("watch_globs") or []:
                pat_s = str(pat).strip()
                if pat_s and not _glob_matches_any_repo_file(pat_s, repo_files, root):
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="doctor:dead-contract-glob",
                            level="ERROR",
                            file=ARCH_REL_PATH,
                            line=1,
                            message=(
                                f"Contract group '{gname}' watch_glob `{pat_s}` matches 0 files in the repository."
                            ),
                            remediation_hint=(
                                f"Update or remove dead watch_glob `{pat_s}` in contract group '{gname}'."
                            ),
                        )
                    )

        ratchet = (arch.get("scope_guard") or {}).get("file_size_ratchet")
        if isinstance(ratchet, dict) and ratchet.get("enabled") is True:
            for pat in ratchet.get("include_globs") or []:
                pat_s = str(pat).strip()
                if pat_s and not _glob_matches_any_repo_file(pat_s, repo_files, root):
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="doctor:dead-ratchet-glob",
                            level="ERROR",
                            file=ARCH_REL_PATH,
                            line=1,
                            message=f"`file_size_ratchet.include_globs` entry `{pat_s}` matches 0 files.",
                            remediation_hint=f"Update or remove dead glob `{pat_s}` in `file_size_ratchet.include_globs`.",
                        )
                    )

    # 4. Check _index.yaml scopes: paths, rule_files, sync_docs
    rules_index = policy.rules_index or {}
    if isinstance(rules_index, dict):
        for idx, scope in enumerate(rules_index.get("scopes") or []):
            if not isinstance(scope, dict):
                continue
            sid = str(scope.get("id") or f"scope-{idx}")
            for pat in scope.get("paths") or []:
                pat_s = str(pat).strip()
                if pat_s and not _glob_matches_any_repo_file(pat_s, repo_files, root):
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="doctor:dead-index-glob",
                            level="ERROR",
                            file=RULES_INDEX_REL_PATH,
                            line=1,
                            message=f"Scope '{sid}' path glob `{pat_s}` matches 0 files in the repository.",
                            remediation_hint=f"Update or remove dead path `{pat_s}` in `{RULES_INDEX_REL_PATH}`.",
                        )
                    )
            for key_name, rid in (("rule_files", "doctor:dead-rule-file"), ("sync_docs", "doctor:dead-sync-doc")):
                for doc_ref in scope.get(key_name) or []:
                    doc_s = to_posix(str(doc_ref).strip())
                    if not doc_s:
                        continue
                    if not _glob_matches_any_repo_file(doc_s, repo_files, root):
                        findings.append(
                            Finding(
                                gate=gate_name,
                                rule_id=rid,
                                level="ERROR",
                                file=RULES_INDEX_REL_PATH,
                                line=1,
                                message=f"Scope '{sid}' `{key_name}` entry `{doc_s}` does not exist in the repository.",
                                remediation_hint=(
                                    f"Create `{doc_s}` or fix the stale reference under scope '{sid}' in `{RULES_INDEX_REL_PATH}`."
                                ),
                            )
                        )

    # 5. Check native pattern rules: config warnings, dead paths, dead related_docs, verify_exists anchors
    sources, _, _ = collect_pattern_rule_sources(root, policy, use_working_tree=True)
    rules, _, pattern_warnings = parse_pattern_sources(sources)
    for pw in pattern_warnings:
        src_file = pw.split(":", 1)[0] if ":" in pw else f"{CONFIG_DIR}/patterns"
        lvl = "ERROR" if ("invalid regex" in pw or "YAML syntax error" in pw) else "WARNING"
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="doctor:pattern-config-error" if lvl == "ERROR" else "doctor:pattern-config-warning",
                level=lvl,
                file=src_file,
                line=1,
                message=pw,
                remediation_hint="Fix the pattern rule syntax or configuration in the referenced YAML file.",
            )
        )

    for rule in rules:
        if rule.rule_id.startswith("preset:"):
            continue
        is_path_ban = rule.match_path_only or rule.pattern == r"\A"
        if not is_path_ban:
            for pat in rule.paths:
                if pat.strip() and not _glob_matches_any_repo_file(pat, repo_files, root):
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="doctor:dead-pattern-glob",
                            level="ERROR",
                            file=rule.source_file or f"{CONFIG_DIR}/patterns",
                            line=1,
                            message=(
                                f"Pattern rule `{rule.rule_id}` path glob `{pat}` matches 0 files in the repository."
                            ),
                            remediation_hint=(
                                f"Update `paths` on rule `{rule.rule_id}` or remove the obsolete rule."
                            ),
                        )
                    )
        for rdoc in rule.related_docs:
            rdoc_s = to_posix(rdoc.strip())
            if rdoc_s and not (root / rdoc_s).exists():
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="doctor:dead-rule-doc",
                        level="ERROR",
                        file=rule.source_file or f"{CONFIG_DIR}/patterns",
                        line=1,
                        message=f"Pattern rule `{rule.rule_id}` references missing related_doc `{rdoc_s}`.",
                        remediation_hint=f"Fix or remove `{rdoc_s}` in `related_docs` for `{rule.rule_id}`.",
                    )
                )
        if rule.verify_exists:
            ve_paths = [str(p) for p in rule.verify_exists.get("paths") or []]
            ve_pat = str(rule.verify_exists.get("pattern") or rule.pattern)
            ve_flags = re.IGNORECASE if rule.verify_exists.get("case_insensitive") else 0
            ve_re = re.compile(ve_pat, ve_flags)
            matched_files = [f for f in repo_files if match_any_glob(f, ve_paths)]
            if not matched_files:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="doctor:stale-rule-anchor",
                        level="ERROR",
                        file=rule.source_file or f"{CONFIG_DIR}/patterns",
                        line=1,
                        message=(
                            f"Pattern rule `{rule.rule_id}` verify_exists paths {ve_paths!r} matched 0 files."
                        ),
                        remediation_hint=(
                            f"Update `verify_exists.paths` on `{rule.rule_id}` to point to the defining layer."
                        ),
                    )
                )
            else:
                found_anchor = False
                for mf in matched_files:
                    txt = _read_text_if_small(root / mf)
                    if txt and ve_re.search(txt):
                        found_anchor = True
                        break
                if not found_anchor:
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="doctor:stale-rule-anchor",
                            level="ERROR",
                            file=rule.source_file or f"{CONFIG_DIR}/patterns",
                            line=1,
                            message=(
                                f"Pattern rule `{rule.rule_id}` anchor regex `{ve_pat}` matched 0 times across "
                                f"{len(matched_files)} file(s) in {ve_paths!r}; guarded table/symbol may be renamed or deleted."
                            ),
                            remediation_hint=(
                                f"Verify whether the guarded symbol/table changed and update `{rule.rule_id}` accordingly."
                            ),
                        )
                    )

    # 6. Check dismissed.md expired entries & dead scopes
    for entry in policy.dismissed_entries:
        if entry.expired:
            findings.append(
                Finding(
                    gate=gate_name,
                    rule_id="doctor:expired-dismissal",
                    level="WARNING",
                    file=DISMISSED_REL_PATH,
                    line=1,
                    message=f"Dismissed waiver `{entry.entry_id}` ({entry.title}) expired on {entry.expires}.",
                    remediation_hint=(
                        f"Re-evaluate `{entry.entry_id}` in `{DISMISSED_REL_PATH}` and renew or prune it."
                    ),
                )
            )
        if entry.scope and entry.scope != "*":
            if not _glob_matches_any_repo_file(entry.scope, repo_files, root):
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="doctor:dead-dismissal-scope",
                        level="ERROR",
                        file=DISMISSED_REL_PATH,
                        line=1,
                        message=f"Dismissed waiver `{entry.entry_id}` scope `{entry.scope}` matches 0 files.",
                        remediation_hint=f"Prune or update stale scope `{entry.scope}` in `{DISMISSED_REL_PATH}`.",
                    )
                )

    # 7. Check pitfalls/*.md and adr/*.md metadata globs + .veriloop/rules/*.md budget
    for subdir in (f"{CONFIG_DIR}/pitfalls", f"{CONFIG_DIR}/adr"):
        card_dir = root / subdir
        if not card_dir.is_dir():
            continue
        for md in sorted(card_dir.glob("*.md")):
            rel = to_posix(md.relative_to(root))
            txt = _read_text_if_small(md)
            if not txt:
                continue
            for pat in _extract_card_globs(txt):
                if not _glob_matches_any_repo_file(pat, repo_files, root):
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="doctor:dead-card-glob",
                            level="WARNING",
                            file=rel,
                            line=1,
                            message=f"Knowledge card '{rel}' references dead path/glob `{pat}` (0 matches).",
                            remediation_hint=f"Update or archive stale path `{pat}` in '{rel}'.",
                        )
                    )

    rules_dir = root / CONFIG_DIR / "rules"
    if rules_dir.is_dir():
        for md in sorted(rules_dir.glob("*.md")):
            rel = to_posix(md.relative_to(root))
            try:
                raw_b = md.read_bytes()
            except OSError:
                continue
            line_cnt = len(raw_b.decode("utf-8", errors="replace").splitlines())
            byte_cnt = len(raw_b)
            if line_cnt > DEFAULT_RULE_DOC_MAX_LINES or byte_cnt > DEFAULT_RULE_DOC_MAX_BYTES:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="doctor:rule-doc-budget",
                        level="WARNING",
                        file=rel,
                        line=1,
                        message=(
                            f"Rule doc '{rel}' exceeds recommended budget ({line_cnt} lines / {byte_cnt} bytes; "
                            f"limit: {DEFAULT_RULE_DOC_MAX_LINES} lines / {DEFAULT_RULE_DOC_MAX_BYTES} bytes)."
                        ),
                        remediation_hint="Keep individual `.veriloop/rules/*.md` files concise and scoped.",
                    )
                )

    # 8. Deterministic documentation dead-path & AGENTS.md budget scan
    dg_cfg = arch.get("doc_guard") if isinstance(arch, dict) else {}
    dg_dict = dg_cfg if isinstance(dg_cfg, dict) else {}
    max_lines = int(dg_dict.get("agents_md_max_lines") or DEFAULT_AGENTS_MAX_LINES)
    max_bytes = int(dg_dict.get("agents_md_max_bytes") or DEFAULT_AGENTS_MAX_BYTES)
    check_bt = normalize_backtick_mode(dg_dict.get("check_backtick_paths"))
    check_paths = (
        [str(p) for p in dg_dict.get("check_paths") if str(p).strip()]
        if isinstance(dg_dict.get("check_paths"), list) and dg_dict.get("check_paths")
        else list(DEFAULT_DOC_CHECK_PATHS)
    )
    ignore_paths = list(DEFAULT_DOC_IGNORE_PATHS)
    if isinstance(dg_dict.get("ignore_paths"), list):
        ignore_paths.extend(str(p) for p in dg_dict["ignore_paths"] if str(p).strip())

    target_docs = [
        f
        for f in repo_files
        if f.lower().endswith(".md")
        and match_any_glob(f, check_paths)
        and not match_any_glob(f, ignore_paths)
    ]
    findings.extend(
        scan_docs_hygiene(
            root,
            policy,
            target_docs=target_docs,
            check_agents_budget=True,
            agents_max_lines=max_lines,
            agents_max_bytes=max_bytes,
            check_backtick_paths=check_bt,
            level="ERROR",
            gate_name=gate_name,
        )
    )

    return DoctorReport(
        repo_root=str(root),
        strict=strict,
        findings=findings,
        metrics={
            "repo_files": len(repo_files),
            "checked_docs": len(target_docs),
            "pattern_rule_files": len(sources),
            "pattern_rules": len(rules),
            "dismissed_entries": len(policy.dismissed_entries),
        },
    )
