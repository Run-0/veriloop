"""Configuration loading, base-branch policy reading (SEC-1), globs, and CODEOWNERS."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from veriloop.constants import (
    ARCH_REL_PATH,
    CONFIG_DIR,
    DEFAULT_FORBID_SKIP_MARKERS,
    DEFAULT_HARD_DENY_PATHS,
    DEFAULT_TEST_GLOBS,
    DEFAULT_WARN_ON_EDIT_PATHS,
    DISMISSED_REL_PATH,
    PATTERNS_DIR_REL,
    PATTERNS_SINGLE_REL_PATH,
    PROFILE_REL_PATH,
    REPORTS_DIR_REL,
    RULES_INDEX_REL_PATH,
)
from veriloop.git_utils import get_ref_sha, read_file_at_ref, ref_exists, to_posix

VALID_TIERS: tuple[str, ...] = ("lite", "standard", "team")


@dataclass(frozen=True)
class ReviewConfig:
    quick_mode_max_files: int = 3
    read_policy_from_base: bool = True
    max_inline_comments: int = 10
    audit_max_findings: int = 50
    confidence_inline_threshold: int = 80
    p0_p1_confidence_floor: int = 65
    confidence_collapse_floor: int = 50
    reviewer_cmd: str | None = None
    falsifier_cmd: str | None = None


@dataclass(frozen=True)
class LoopConfig:
    max_auto_fix_retries: int = 3
    test_cmd_timeout_sec: int = 600


@dataclass(frozen=True)
class TeamConfig:
    codeowners_path: str = ".github/CODEOWNERS"
    require_pr_for_rule_changes: bool = True


@dataclass(frozen=True)
class ProfileConfig:
    version: int = 1
    tier: str = "lite"
    base_branch: str = "main"
    review: ReviewConfig = field(default_factory=ReviewConfig)
    loop: LoopConfig = field(default_factory=LoopConfig)
    team: TeamConfig = field(default_factory=TeamConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "tier": self.tier,
            "base_branch": self.base_branch,
            "review": {
                "quick_mode_max_files": self.review.quick_mode_max_files,
                "read_policy_from_base": self.review.read_policy_from_base,
                "max_inline_comments": self.review.max_inline_comments,
                "audit_max_findings": self.review.audit_max_findings,
                "confidence_inline_threshold": self.review.confidence_inline_threshold,
                "p0_p1_confidence_floor": self.review.p0_p1_confidence_floor,
                "confidence_collapse_floor": self.review.confidence_collapse_floor,
                "reviewer_cmd": self.review.reviewer_cmd,
                "falsifier_cmd": self.review.falsifier_cmd,
            },
            "loop": {
                "max_auto_fix_retries": self.loop.max_auto_fix_retries,
                "test_cmd_timeout_sec": self.loop.test_cmd_timeout_sec,
            },
            "team": {
                "codeowners_path": self.team.codeowners_path,
                "require_pr_for_rule_changes": self.team.require_pr_for_rule_changes,
            },
        }


DEFAULT_PROFILE: dict[str, Any] = ProfileConfig().to_dict()

_PROFILE_TOP_KEYS = frozenset({"version", "tier", "base_branch", "review", "loop", "team"})
_PROFILE_REVIEW_KEYS = frozenset(
    {
        "quick_mode_max_files",
        "read_policy_from_base",
        "max_inline_comments",
        "audit_max_findings",
        "confidence_inline_threshold",
        "p0_p1_confidence_floor",
        "confidence_collapse_floor",
        "reviewer_cmd",
        "falsifier_cmd",
    }
)
_PROFILE_LOOP_KEYS = frozenset({"max_auto_fix_retries", "test_cmd_timeout_sec"})
_PROFILE_TEAM_KEYS = frozenset({"codeowners_path", "require_pr_for_rule_changes"})

_ARCH_TOP_KEYS = frozenset(
    {
        "version",
        "project",
        "modules",
        "registered_top_dirs",
        "protected_paths",
        "test_integrity",
        "scope_guard",
        "contract_groups",
        "semgrep",
        "doc_guard",
        "hygiene_tools",
        "fast_full_graph_max_source_files",
        "detect_file_cycles",
        "file_cycle_level",
        "path_aliases",
    }
)
_ARCH_SECTION_KEYS: dict[str, frozenset[str]] = {
    "project": frozenset({"name", "tier", "stacks"}),
    "protected_paths": frozenset({"hard_deny_silent_edit", "warn_on_edit", "append_only_paths"}),
    "test_integrity": frozenset(
        {
            "enabled",
            "test_globs",
            "block_deleted_tests_without_tag",
            "forbid_skip_markers",
            "max_escape_hatch_additions",
        }
    ),
    "scope_guard": frozenset(
        {
            "max_files_changed_warn",
            "max_lines_changed_warn",
            "max_unrelated_modules_warn",
            "flag_new_dependencies",
            "file_size_ratchet",
        }
    ),
    "semgrep": frozenset({"enabled", "rule_dirs", "fail_on_severity"}),
    "doc_guard": frozenset(
        {
            "enabled",
            "level",
            "check_paths",
            "ignore_paths",
            "agents_md_max_lines",
            "agents_md_max_bytes",
            "check_backtick_paths",
            "sync_docs_level",
        }
    ),
    "hygiene_tools": frozenset({"enabled", "tools", "timeout_sec"}),
}
_HYGIENE_TOOL_KEYS = frozenset(
    {"name", "enabled", "level", "paths", "exclude_paths", "run_in_fast", "args", "timeout_sec", "cwd"}
)
_FILE_SIZE_RATCHET_KEYS = frozenset(
    {
        "enabled",
        "level",
        "max_new_file_lines",
        "forbid_oversized_growth",
        "include_globs",
        "exclude_globs",
    }
)
_ARCH_MODULE_KEYS = frozenset(
    {"name", "paths", "allow_imports_from", "forbid_imports_from", "adr", "description"}
)
_ARCH_CONTRACT_GROUP_KEYS = frozenset(
    {"name", "watch_globs", "exclude_globs", "require_contract_signals", "description"}
)
_RULES_INDEX_TOP_KEYS = frozenset({"version", "scopes"})
_RULES_INDEX_SCOPE_KEYS = frozenset(
    {"id", "paths", "rule_files", "pitfall_tags", "sync_docs", "sync_docs_level", "description"}
)


def _check_unknown_keys(
    mapping: dict[str, Any],
    allowed: frozenset[str],
    prefix: str,
    warnings: list[str],
) -> None:
    for key in sorted(mapping):
        if key not in allowed:
            warnings.append(f"{prefix}: unknown key '{key}' (ignored; check spelling).")


def _coerce_int(
    raw: Any,
    field_path: str,
    default: int,
    warnings: list[str],
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        warnings.append(f"{field_path}: expected integer, got boolean {raw!r}; using default {default}.")
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        warnings.append(f"{field_path}: expected integer, got {raw!r}; using default {default}.")
        return default
    if (min_value is not None and val < min_value) or (max_value is not None and val > max_value):
        warnings.append(f"{field_path}: value {val} out of expected range; using default {default}.")
        return default
    return val


def _coerce_bool(raw: Any, field_path: str, default: bool, warnings: list[str]) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    warnings.append(f"{field_path}: expected boolean, got {raw!r}; using default {default}.")
    return default


def _coerce_str(
    raw: Any,
    field_path: str,
    default: str,
    warnings: list[str],
    *,
    allow_empty: bool = False,
) -> str:
    if raw is None:
        return default
    if not isinstance(raw, str) or (not allow_empty and not raw.strip()):
        warnings.append(f"{field_path}: expected non-empty string, got {raw!r}; using default {default!r}.")
        return default
    return raw.strip()


def _coerce_optional_str(raw: Any, field_path: str, warnings: list[str]) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        warnings.append(f"{field_path}: expected string or null, got {raw!r}; ignoring value.")
        return None
    cleaned = raw.strip()
    return cleaned or None


def validate_profile_dict(raw: dict[str, Any] | None) -> tuple[ProfileConfig, list[str]]:
    """Validate and coerce raw `profile.yaml` dict into a typed `ProfileConfig` + warnings."""
    defaults = ProfileConfig()
    warnings: list[str] = []
    if not raw:
        return defaults, warnings
    if not isinstance(raw, dict):
        warnings.append(f"{PROFILE_REL_PATH}: expected YAML mapping at root; using defaults.")
        return defaults, warnings

    _check_unknown_keys(raw, _PROFILE_TOP_KEYS, PROFILE_REL_PATH, warnings)

    version = _coerce_int(raw.get("version"), f"{PROFILE_REL_PATH}:version", defaults.version, warnings, min_value=1)
    tier_raw = raw.get("tier")
    if tier_raw is None:
        tier = defaults.tier
    elif isinstance(tier_raw, str) and tier_raw.strip().lower() in VALID_TIERS:
        tier = tier_raw.strip().lower()
    else:
        warnings.append(
            f"{PROFILE_REL_PATH}:tier: invalid tier {tier_raw!r} (expected one of {', '.join(VALID_TIERS)}); "
            f"using default {defaults.tier!r}."
        )
        tier = defaults.tier
    base_branch = _coerce_str(
        raw.get("base_branch"), f"{PROFILE_REL_PATH}:base_branch", defaults.base_branch, warnings
    )

    raw_review = raw.get("review")
    if raw_review is not None and not isinstance(raw_review, dict):
        warnings.append(f"{PROFILE_REL_PATH}:review: expected mapping, got {type(raw_review).__name__}; using defaults.")
        raw_review = {}
    rev_dict: dict[str, Any] = raw_review or {}
    _check_unknown_keys(rev_dict, _PROFILE_REVIEW_KEYS, f"{PROFILE_REL_PATH}:review", warnings)
    rev_def = defaults.review
    review_cfg = ReviewConfig(
        quick_mode_max_files=_coerce_int(
            rev_dict.get("quick_mode_max_files"),
            f"{PROFILE_REL_PATH}:review.quick_mode_max_files",
            rev_def.quick_mode_max_files,
            warnings,
            min_value=0,
        ),
        read_policy_from_base=_coerce_bool(
            rev_dict.get("read_policy_from_base"),
            f"{PROFILE_REL_PATH}:review.read_policy_from_base",
            rev_def.read_policy_from_base,
            warnings,
        ),
        max_inline_comments=_coerce_int(
            rev_dict.get("max_inline_comments"),
            f"{PROFILE_REL_PATH}:review.max_inline_comments",
            rev_def.max_inline_comments,
            warnings,
            min_value=1,
        ),
        audit_max_findings=_coerce_int(
            rev_dict.get("audit_max_findings"),
            f"{PROFILE_REL_PATH}:review.audit_max_findings",
            rev_def.audit_max_findings,
            warnings,
            min_value=1,
        ),
        confidence_inline_threshold=_coerce_int(
            rev_dict.get("confidence_inline_threshold"),
            f"{PROFILE_REL_PATH}:review.confidence_inline_threshold",
            rev_def.confidence_inline_threshold,
            warnings,
            min_value=0,
            max_value=100,
        ),
        p0_p1_confidence_floor=_coerce_int(
            rev_dict.get("p0_p1_confidence_floor"),
            f"{PROFILE_REL_PATH}:review.p0_p1_confidence_floor",
            rev_def.p0_p1_confidence_floor,
            warnings,
            min_value=0,
            max_value=100,
        ),
        confidence_collapse_floor=_coerce_int(
            rev_dict.get("confidence_collapse_floor"),
            f"{PROFILE_REL_PATH}:review.confidence_collapse_floor",
            rev_def.confidence_collapse_floor,
            warnings,
            min_value=0,
            max_value=100,
        ),
        reviewer_cmd=_coerce_optional_str(
            rev_dict.get("reviewer_cmd"), f"{PROFILE_REL_PATH}:review.reviewer_cmd", warnings
        ),
        falsifier_cmd=_coerce_optional_str(
            rev_dict.get("falsifier_cmd"), f"{PROFILE_REL_PATH}:review.falsifier_cmd", warnings
        ),
    )

    raw_loop = raw.get("loop")
    if raw_loop is not None and not isinstance(raw_loop, dict):
        warnings.append(f"{PROFILE_REL_PATH}:loop: expected mapping, got {type(raw_loop).__name__}; using defaults.")
        raw_loop = {}
    loop_dict: dict[str, Any] = raw_loop or {}
    _check_unknown_keys(loop_dict, _PROFILE_LOOP_KEYS, f"{PROFILE_REL_PATH}:loop", warnings)
    loop_def = defaults.loop
    loop_cfg = LoopConfig(
        max_auto_fix_retries=_coerce_int(
            loop_dict.get("max_auto_fix_retries"),
            f"{PROFILE_REL_PATH}:loop.max_auto_fix_retries",
            loop_def.max_auto_fix_retries,
            warnings,
            min_value=1,
        ),
        test_cmd_timeout_sec=_coerce_int(
            loop_dict.get("test_cmd_timeout_sec"),
            f"{PROFILE_REL_PATH}:loop.test_cmd_timeout_sec",
            loop_def.test_cmd_timeout_sec,
            warnings,
            min_value=1,
        ),
    )

    raw_team = raw.get("team")
    if raw_team is not None and not isinstance(raw_team, dict):
        warnings.append(f"{PROFILE_REL_PATH}:team: expected mapping, got {type(raw_team).__name__}; using defaults.")
        raw_team = {}
    team_dict: dict[str, Any] = raw_team or {}
    _check_unknown_keys(team_dict, _PROFILE_TEAM_KEYS, f"{PROFILE_REL_PATH}:team", warnings)
    team_def = defaults.team
    team_cfg = TeamConfig(
        codeowners_path=_coerce_str(
            team_dict.get("codeowners_path"),
            f"{PROFILE_REL_PATH}:team.codeowners_path",
            team_def.codeowners_path,
            warnings,
        ),
        require_pr_for_rule_changes=_coerce_bool(
            team_dict.get("require_pr_for_rule_changes"),
            f"{PROFILE_REL_PATH}:team.require_pr_for_rule_changes",
            team_def.require_pr_for_rule_changes,
            warnings,
        ),
    )

    return (
        ProfileConfig(
            version=version,
            tier=tier,
            base_branch=base_branch,
            review=review_cfg,
            loop=loop_cfg,
            team=team_cfg,
        ),
        warnings,
    )


def validate_architecture_dict(raw: dict[str, Any] | None) -> list[str]:
    """Validate `architecture.yaml` keys and core types, returning non-blocking warnings."""
    warnings: list[str] = []
    if not raw:
        return warnings
    if not isinstance(raw, dict):
        return [f"{ARCH_REL_PATH}: expected YAML mapping at root."]

    _check_unknown_keys(raw, _ARCH_TOP_KEYS, ARCH_REL_PATH, warnings)

    for sec_name, allowed_keys in _ARCH_SECTION_KEYS.items():
        sec_val = raw.get(sec_name)
        if sec_val is None:
            continue
        if not isinstance(sec_val, dict):
            warnings.append(f"{ARCH_REL_PATH}:{sec_name}: expected mapping, got {type(sec_val).__name__}.")
            continue
        _check_unknown_keys(sec_val, allowed_keys, f"{ARCH_REL_PATH}:{sec_name}", warnings)

    # Validate integer thresholds inside scope_guard and test_integrity
    scope_guard = raw.get("scope_guard")
    if isinstance(scope_guard, dict):
        for int_key in ("max_files_changed_warn", "max_lines_changed_warn", "max_unrelated_modules_warn"):
            if int_key in scope_guard:
                _coerce_int(
                    scope_guard.get(int_key),
                    f"{ARCH_REL_PATH}:scope_guard.{int_key}",
                    1,
                    warnings,
                    min_value=1,
                )
        ratchet = scope_guard.get("file_size_ratchet")
        if ratchet is not None:
            if not isinstance(ratchet, dict):
                warnings.append(
                    f"{ARCH_REL_PATH}:scope_guard.file_size_ratchet: expected mapping, got {type(ratchet).__name__}."
                )
            else:
                _check_unknown_keys(
                    ratchet,
                    _FILE_SIZE_RATCHET_KEYS,
                    f"{ARCH_REL_PATH}:scope_guard.file_size_ratchet",
                    warnings,
                )
                if "enabled" in ratchet:
                    _coerce_bool(
                        ratchet.get("enabled"),
                        f"{ARCH_REL_PATH}:scope_guard.file_size_ratchet.enabled",
                        False,
                        warnings,
                    )
                if "forbid_oversized_growth" in ratchet:
                    _coerce_bool(
                        ratchet.get("forbid_oversized_growth"),
                        f"{ARCH_REL_PATH}:scope_guard.file_size_ratchet.forbid_oversized_growth",
                        True,
                        warnings,
                    )
                if "max_new_file_lines" in ratchet:
                    _coerce_int(
                        ratchet.get("max_new_file_lines"),
                        f"{ARCH_REL_PATH}:scope_guard.file_size_ratchet.max_new_file_lines",
                        600,
                        warnings,
                        min_value=1,
                    )
                if "level" in ratchet and ratchet.get("level") is not None:
                    lvl_raw = ratchet.get("level")
                    if not isinstance(lvl_raw, str) or lvl_raw.strip().upper() not in ("ERROR", "WARNING"):
                        warnings.append(
                            f"{ARCH_REL_PATH}:scope_guard.file_size_ratchet.level: "
                            f"invalid level {lvl_raw!r} (expected 'ERROR' or 'WARNING'); using 'ERROR'."
                        )
                for gkey in ("include_globs", "exclude_globs"):
                    if gkey in ratchet and ratchet.get(gkey) is not None and not isinstance(ratchet.get(gkey), list):
                        warnings.append(
                            f"{ARCH_REL_PATH}:scope_guard.file_size_ratchet.{gkey}: expected list."
                        )

    prot = raw.get("protected_paths")
    if isinstance(prot, dict):
        ao = prot.get("append_only_paths")
        if ao is not None and not isinstance(ao, list):
            warnings.append(f"{ARCH_REL_PATH}:protected_paths.append_only_paths: expected list.")
    test_int = raw.get("test_integrity")
    if isinstance(test_int, dict) and "max_escape_hatch_additions" in test_int:
        _coerce_int(
            test_int.get("max_escape_hatch_additions"),
            f"{ARCH_REL_PATH}:test_integrity.max_escape_hatch_additions",
            2,
            warnings,
            min_value=0,
        )

    modules = raw.get("modules")
    if modules is not None:
        if not isinstance(modules, list):
            warnings.append(f"{ARCH_REL_PATH}:modules: expected list, got {type(modules).__name__}.")
        else:
            for idx, mod in enumerate(modules):
                if not isinstance(mod, dict):
                    warnings.append(f"{ARCH_REL_PATH}:modules[{idx}]: expected mapping.")
                    continue
                _check_unknown_keys(mod, _ARCH_MODULE_KEYS, f"{ARCH_REL_PATH}:modules[{idx}]", warnings)

    contract_groups = raw.get("contract_groups")
    if contract_groups is not None:
        if not isinstance(contract_groups, list):
            warnings.append(
                f"{ARCH_REL_PATH}:contract_groups: expected list, got {type(contract_groups).__name__}."
            )
        else:
            for idx, grp in enumerate(contract_groups):
                if not isinstance(grp, dict):
                    warnings.append(f"{ARCH_REL_PATH}:contract_groups[{idx}]: expected mapping.")
                    continue
                _check_unknown_keys(
                    grp, _ARCH_CONTRACT_GROUP_KEYS, f"{ARCH_REL_PATH}:contract_groups[{idx}]", warnings
                )
                for gkey in ("watch_globs", "exclude_globs"):
                    if gkey in grp and grp.get(gkey) is not None and not isinstance(grp.get(gkey), list):
                        warnings.append(
                            f"{ARCH_REL_PATH}:contract_groups[{idx}].{gkey}: expected list."
                        )
                if "require_contract_signals" in grp:
                    _coerce_bool(
                        grp.get("require_contract_signals"),
                        f"{ARCH_REL_PATH}:contract_groups[{idx}].require_contract_signals",
                        False,
                        warnings,
                    )

    doc_guard = raw.get("doc_guard")
    if isinstance(doc_guard, dict):
        if "enabled" in doc_guard:
            _coerce_bool(doc_guard.get("enabled"), f"{ARCH_REL_PATH}:doc_guard.enabled", True, warnings)
        if "check_backtick_paths" in doc_guard and doc_guard.get("check_backtick_paths") is not None:
            cbp = doc_guard.get("check_backtick_paths")
            if isinstance(cbp, bool):
                pass
            elif isinstance(cbp, str) and cbp.strip().lower() in ("maps", "all", "off", "none", "false", "true"):
                pass
            else:
                warnings.append(
                    f"{ARCH_REL_PATH}:doc_guard.check_backtick_paths: invalid value {cbp!r} "
                    "(expected 'maps', 'all', 'off', or boolean); using 'maps'."
                )
        if "agents_md_max_lines" in doc_guard:
            _coerce_int(
                doc_guard.get("agents_md_max_lines"),
                f"{ARCH_REL_PATH}:doc_guard.agents_md_max_lines",
                100,
                warnings,
                min_value=1,
            )
        if "agents_md_max_bytes" in doc_guard:
            _coerce_int(
                doc_guard.get("agents_md_max_bytes"),
                f"{ARCH_REL_PATH}:doc_guard.agents_md_max_bytes",
                4096,
                warnings,
                min_value=1,
            )
        if "level" in doc_guard and doc_guard.get("level") is not None:
            dg_lvl = doc_guard.get("level")
            if not isinstance(dg_lvl, str) or dg_lvl.strip().upper() not in ("ERROR", "WARNING"):
                warnings.append(
                    f"{ARCH_REL_PATH}:doc_guard.level: invalid level {dg_lvl!r} (expected 'ERROR' or 'WARNING'); using 'WARNING'."
                )
        if "sync_docs_level" in doc_guard and doc_guard.get("sync_docs_level") is not None:
            sd_lvl = doc_guard.get("sync_docs_level")
            if not isinstance(sd_lvl, str) or sd_lvl.strip().upper() not in ("ERROR", "WARNING", "INFO"):
                warnings.append(
                    f"{ARCH_REL_PATH}:doc_guard.sync_docs_level: invalid level {sd_lvl!r} "
                    "(expected 'ERROR', 'WARNING', or 'INFO'); using 'WARNING'."
                )
        for gkey in ("check_paths", "ignore_paths"):
            if gkey in doc_guard and doc_guard.get(gkey) is not None and not isinstance(doc_guard.get(gkey), list):
                warnings.append(f"{ARCH_REL_PATH}:doc_guard.{gkey}: expected list.")

    hygiene_tools = raw.get("hygiene_tools")
    if isinstance(hygiene_tools, dict):
        if "enabled" in hygiene_tools:
            _coerce_bool(
                hygiene_tools.get("enabled"),
                f"{ARCH_REL_PATH}:hygiene_tools.enabled",
                False,
                warnings,
            )
        if "timeout_sec" in hygiene_tools:
            _coerce_int(
                hygiene_tools.get("timeout_sec"),
                f"{ARCH_REL_PATH}:hygiene_tools.timeout_sec",
                60,
                warnings,
                min_value=1,
            )
        raw_tools = hygiene_tools.get("tools")
        if raw_tools is not None:
            if not isinstance(raw_tools, list):
                warnings.append(f"{ARCH_REL_PATH}:hygiene_tools.tools: expected list.")
            else:
                for idx, entry in enumerate(raw_tools):
                    if isinstance(entry, str):
                        continue
                    if not isinstance(entry, dict):
                        warnings.append(
                            f"{ARCH_REL_PATH}:hygiene_tools.tools[{idx}]: expected string or mapping."
                        )
                        continue
                    _check_unknown_keys(
                        entry,
                        _HYGIENE_TOOL_KEYS,
                        f"{ARCH_REL_PATH}:hygiene_tools.tools[{idx}]",
                        warnings,
                    )
                    if "enabled" in entry:
                        _coerce_bool(
                            entry.get("enabled"),
                            f"{ARCH_REL_PATH}:hygiene_tools.tools[{idx}].enabled",
                            True,
                            warnings,
                        )
                    if "run_in_fast" in entry:
                        _coerce_bool(
                            entry.get("run_in_fast"),
                            f"{ARCH_REL_PATH}:hygiene_tools.tools[{idx}].run_in_fast",
                            False,
                            warnings,
                        )
                    if "timeout_sec" in entry:
                        _coerce_int(
                            entry.get("timeout_sec"),
                            f"{ARCH_REL_PATH}:hygiene_tools.tools[{idx}].timeout_sec",
                            60,
                            warnings,
                            min_value=1,
                        )
                    if "level" in entry and entry.get("level") is not None:
                        tlvl = entry.get("level")
                        if not isinstance(tlvl, str) or tlvl.strip().upper() not in ("ERROR", "WARNING"):
                            warnings.append(
                                f"{ARCH_REL_PATH}:hygiene_tools.tools[{idx}].level: invalid level {tlvl!r} "
                                "(expected 'ERROR' or 'WARNING'); using 'WARNING'."
                            )
                    for lkey in ("paths", "exclude_paths", "args"):
                        if lkey in entry and entry.get(lkey) is not None and not isinstance(entry.get(lkey), list):
                            warnings.append(
                                f"{ARCH_REL_PATH}:hygiene_tools.tools[{idx}].{lkey}: expected list."
                            )

    reg_dirs = raw.get("registered_top_dirs")
    if reg_dirs is not None and not isinstance(reg_dirs, list):
        warnings.append(
            f"{ARCH_REL_PATH}:registered_top_dirs: expected list, got {type(reg_dirs).__name__}."
        )

    if "fast_full_graph_max_source_files" in raw:
        _coerce_int(
            raw.get("fast_full_graph_max_source_files"),
            f"{ARCH_REL_PATH}:fast_full_graph_max_source_files",
            600,
            warnings,
            min_value=1,
        )

    if "detect_file_cycles" in raw:
        _coerce_bool(
            raw.get("detect_file_cycles"),
            f"{ARCH_REL_PATH}:detect_file_cycles",
            True,
            warnings,
        )

    if "file_cycle_level" in raw and raw.get("file_cycle_level") is not None:
        fc_lvl = raw.get("file_cycle_level")
        if not isinstance(fc_lvl, str) or fc_lvl.strip().upper() not in ("ERROR", "WARNING"):
            warnings.append(
                f"{ARCH_REL_PATH}:file_cycle_level: "
                f"invalid level {fc_lvl!r} (expected 'ERROR' or 'WARNING'); using 'WARNING'."
            )

    path_aliases = raw.get("path_aliases")
    if path_aliases is not None and not isinstance(path_aliases, dict):
        warnings.append(
            f"{ARCH_REL_PATH}:path_aliases: expected mapping, got {type(path_aliases).__name__}."
        )

    return warnings


def validate_rules_index_dict(raw: dict[str, Any] | None) -> list[str]:
    """Validate `.veriloop/rules/_index.yaml` keys and core types, returning non-blocking warnings."""
    warnings: list[str] = []
    if not raw:
        return warnings
    if not isinstance(raw, dict):
        return [f"{RULES_INDEX_REL_PATH}: expected YAML mapping at root."]

    _check_unknown_keys(raw, _RULES_INDEX_TOP_KEYS, RULES_INDEX_REL_PATH, warnings)
    scopes = raw.get("scopes")
    if scopes is not None:
        if not isinstance(scopes, list):
            warnings.append(
                f"{RULES_INDEX_REL_PATH}:scopes: expected list, got {type(scopes).__name__}."
            )
        else:
            for idx, scope in enumerate(scopes):
                if not isinstance(scope, dict):
                    warnings.append(f"{RULES_INDEX_REL_PATH}:scopes[{idx}]: expected mapping.")
                    continue
                _check_unknown_keys(
                    scope, _RULES_INDEX_SCOPE_KEYS, f"{RULES_INDEX_REL_PATH}:scopes[{idx}]", warnings
                )
                for lkey in ("paths", "rule_files", "pitfall_tags", "sync_docs"):
                    if lkey in scope and scope.get(lkey) is not None and not isinstance(scope.get(lkey), list):
                        warnings.append(
                            f"{RULES_INDEX_REL_PATH}:scopes[{idx}].{lkey}: expected list."
                        )
                if "sync_docs_level" in scope and scope.get("sync_docs_level") is not None:
                    lvl = scope.get("sync_docs_level")
                    if not isinstance(lvl, str) or lvl.strip().upper() not in ("ERROR", "WARNING", "INFO"):
                        warnings.append(
                            f"{RULES_INDEX_REL_PATH}:scopes[{idx}].sync_docs_level: invalid level {lvl!r} "
                            "(expected 'ERROR', 'WARNING', or 'INFO'); using 'WARNING'."
                        )
    return warnings


def _find_matching_brace(pat: str, start: int) -> tuple[int, list[str]] | None:
    """Find matching `}` for `{...}` at `start` and split top-level comma alternatives."""
    depth = 0
    in_bracket = False
    alts: list[str] = []
    cur: list[str] = []
    i = start
    n = len(pat)
    while i < n:
        ch = pat[i]
        if in_bracket:
            cur.append(ch)
            if ch == "]":
                in_bracket = False
        elif ch == "[":
            in_bracket = True
            cur.append(ch)
        elif ch == "{":
            if depth > 0:
                cur.append(ch)
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                alts.append("".join(cur))
                return (i, alts) if len(alts) >= 2 else None
            cur.append(ch)
        elif ch == "," and depth == 1:
            alts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    return None


def _glob_to_regex_body(pat: str) -> str:
    """Translate a POSIX glob (including `**/` and `{a,b}` brace groups) into a regex fragment."""
    i = 0
    n = len(pat)
    regex_parts: list[str] = []
    while i < n:
        ch = pat[i]
        if ch == "*":
            if i + 1 < n and pat[i + 1] == "*":
                if i + 2 < n and pat[i + 2] == "/":
                    # `**/` matches zero or more directories
                    regex_parts.append("(?:.*/)?")
                    i += 3
                else:
                    regex_parts.append(".*")
                    i += 2
            else:
                regex_parts.append("[^/]*")
                i += 1
        elif ch == "?":
            regex_parts.append("[^/]")
            i += 1
        elif ch == "[":
            end = pat.find("]", i + 1)
            if end == -1:
                regex_parts.append(re.escape(ch))
                i += 1
            else:
                inner = pat[i + 1 : end]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                if not inner or inner == "^" or "[" in inner or "/" in inner or "..." in inner:
                    regex_parts.append(re.escape(ch))
                    i += 1
                else:
                    cand = f"[{inner}]"
                    try:
                        re.compile(cand)
                    except re.error:
                        regex_parts.append(re.escape(ch))
                        i += 1
                    else:
                        regex_parts.append(cand)
                        i = end + 1
        elif ch == "{":
            brace = _find_matching_brace(pat, i)
            if brace is None:
                regex_parts.append(re.escape(ch))
                i += 1
            else:
                end_idx, alts = brace
                alt_regexes = [_glob_to_regex_body(alt) for alt in alts]
                regex_parts.append("(?:" + "|".join(alt_regexes) + ")")
                i = end_idx + 1
        else:
            regex_parts.append(re.escape(ch))
            i += 1
    return "".join(regex_parts)


@lru_cache(maxsize=512)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a POSIX glob pattern with reliable `**` and `{a,b}` brace alternation matching."""
    pat = to_posix(pattern)
    return re.compile("^" + _glob_to_regex_body(pat) + "$")


def match_glob(path: str, pattern: str) -> bool:
    """Match a relative path against a POSIX glob pattern."""
    return bool(_compile_glob(pattern).match(to_posix(path)))


def match_any_glob(path: str, patterns: list[str] | tuple[str, ...]) -> bool:
    posix = to_posix(path)
    return any(match_glob(posix, pat) for pat in patterns)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


def _safe_load_yaml(text: str | None) -> dict[str, Any] | None:
    if not text or not text.strip():
        return None
    data = yaml.safe_load(text)
    if isinstance(data, dict):
        return data
    return None


@dataclass
class DismissedEntry:
    entry_id: str
    title: str
    scope: str
    category: str
    reason: str
    expires: str | None = None
    expired: bool = False

    def matches(self, file_path: str, category: str = "", title: str = "") -> bool:
        if self.expired:
            return False
        posix = to_posix(file_path)
        scope_ok = not self.scope or self.scope == "*" or match_glob(posix, self.scope) or posix == to_posix(self.scope)
        if not scope_ok:
            return False
        if not self.category or self.category == "*":
            return True
        norm_cat = self.category.lower().strip()
        haystack = f"{category} {title}".lower()
        return norm_cat in haystack or category.lower().strip() == norm_cat


_DISM_HEADING_RE = re.compile(r"^###\s+(DISM-\d+)\s*\|\s*(.+)$")
_DISM_FIELD_RE = re.compile(r"^-\s+\*\*(.+?)\*\*:\s*(.+)$")
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def parse_dismissed_md(text: str | None, *, today: dt.date | None = None) -> list[DismissedEntry]:
    """Parse structured `.veriloop/dismissed.md` entries (ignoring HTML comments)."""
    if not text:
        return []
    cleaned_text = _HTML_COMMENT_RE.sub("", text)
    now = today or dt.date.today()
    entries: list[DismissedEntry] = []
    current: dict[str, str] | None = None

    def flush() -> None:
        nonlocal current
        if not current:
            return
        expires_raw = current.get("expires")
        expired = False
        if expires_raw:
            m = _ISO_DATE_RE.search(expires_raw)
            if m:
                try:
                    exp_date = dt.date.fromisoformat(m.group(1))
                    expired = exp_date < now
                except ValueError:
                    pass
        entries.append(
            DismissedEntry(
                entry_id=current["id"],
                title=current["title"],
                scope=current.get("scope", "").strip("` "),
                category=current.get("category", "").strip("` "),
                reason=current.get("reason", "").strip(),
                expires=expires_raw,
                expired=expired,
            )
        )
        current = None

    for raw_line in cleaned_text.splitlines():
        line = raw_line.strip()
        hm = _DISM_HEADING_RE.match(line)
        if hm:
            flush()
            current = {"id": hm.group(1), "title": hm.group(2).strip()}
            continue
        if current is None:
            continue
        fm = _DISM_FIELD_RE.match(line)
        if fm:
            key = fm.group(1).strip().lower()
            val = fm.group(2).strip()
            if "scope" in key:
                current["scope"] = val
            elif "category" in key or "pattern" in key:
                current["category"] = val
            elif "reason" in key:
                current["reason"] = val
            elif "expire" in key or "review" in key:
                current["expires"] = val
    flush()
    return entries


def parse_codeowners(text: str | None) -> list[tuple[str, list[str]]]:
    """Parse a GitHub CODEOWNERS file into `(pattern, owners)` tuples."""
    if not text:
        return []
    rules: list[tuple[str, list[str]]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        tokens = line.split()
        if len(tokens) < 2:
            continue
        pattern = tokens[0]
        owners = [tok for tok in tokens[1:] if tok.startswith("@") or "@" in tok]
        if owners:
            rules.append((pattern, owners))
    return rules


def match_codeowners(rel_path: str, rules: list[tuple[str, list[str]]]) -> list[str]:
    """Match a path against CODEOWNERS rules (last matching rule wins, per GitHub spec)."""
    posix = to_posix(rel_path)
    matched: list[str] = []
    for raw_pat, owners in rules:
        pat = raw_pat
        if pat == "*":
            matched = owners
            continue
        anchored = pat.startswith("/")
        pat = pat.lstrip("/")
        if pat.endswith("/"):
            pat = pat + "**"
        if anchored:
            ok = match_glob(posix, pat) or match_glob(posix, f"{pat}/**")
        else:
            ok = (
                match_glob(posix, pat)
                or match_glob(posix, f"**/{pat}")
                or match_glob(posix, f"**/{pat}/**")
            )
        if ok:
            matched = owners
    return matched


@dataclass
class PolicyBundle:
    """Resolved project policy with SEC-1 base-branch provenance tracking."""

    repo_root: Path
    profile: dict[str, Any]
    architecture: dict[str, Any] | None
    rules_index: dict[str, Any] | None
    dismissed_entries: list[DismissedEntry]
    policy_source: str
    base_ref: str | None
    base_sha: str | None
    profile_source: str = "missing"
    policy_modified_in_diff: list[str] = field(default_factory=list)
    codeowners_rules: list[tuple[str, list[str]]] = field(default_factory=list)
    profile_cfg: ProfileConfig = field(default_factory=ProfileConfig)
    config_warnings: list[str] = field(default_factory=list)

    @property
    def tier(self) -> str:
        return self.profile_cfg.tier

    @property
    def hard_deny_paths(self) -> list[str]:
        configured = (
            (self.architecture or {}).get("protected_paths", {}).get("hard_deny_silent_edit", [])
        )
        # SEC-1: always enforce default protected policy files even if omitted
        combined: list[str] = list(DEFAULT_HARD_DENY_PATHS)
        for item in configured:
            if item not in combined:
                combined.append(str(item))
        return combined

    @property
    def warn_on_edit_paths(self) -> list[str]:
        configured = (self.architecture or {}).get("protected_paths", {}).get("warn_on_edit", [])
        if configured:
            return [str(p) for p in configured]
        return list(DEFAULT_WARN_ON_EDIT_PATHS)

    def resolve_owners(self, rel_path: str) -> list[str]:
        return match_codeowners(rel_path, self.codeowners_rules)


def _read_policy_text(
    repo_root: Path,
    rel_path: str,
    base_ref: str | None,
    read_from_base: bool,
) -> tuple[str | None, str]:
    """Read a policy file from base ref when configured, falling back on first-init."""
    if read_from_base and base_ref and ref_exists(repo_root, base_ref):
        base_text = read_file_at_ref(repo_root, base_ref, rel_path)
        if base_text is not None:
            return base_text, "base"
        # Fallback if the file does not exist on base yet (first initialization commit)
        local_file = repo_root / rel_path
        if local_file.is_file():
            return local_file.read_text(encoding="utf-8", errors="replace"), "first-init"
        return None, "missing"

    local_file = repo_root / rel_path
    if local_file.is_file():
        return local_file.read_text(encoding="utf-8", errors="replace"), "working_tree"
    return None, "missing"


def load_policy(
    repo_root: Path,
    base_ref: str | None = None,
    changed_paths: set[str] | None = None,
) -> PolicyBundle:
    """Load profile, architecture, rules index, and dismissed ledger honoring SEC-1."""
    repo_root = repo_root.resolve()
    # Read profile from working tree first to check read_policy_from_base preference,
    # while preferring base profile if present on base to prevent disabling read_policy_from_base.
    local_profile_path = repo_root / PROFILE_REL_PATH
    local_profile = (
        _safe_load_yaml(local_profile_path.read_text(encoding="utf-8", errors="replace"))
        if local_profile_path.is_file()
        else None
    )
    base_profile = None
    has_base_ref = bool(base_ref and ref_exists(repo_root, base_ref))
    if has_base_ref and base_ref:
        base_profile = _safe_load_yaml(read_file_at_ref(repo_root, base_ref, PROFILE_REL_PATH))

    if base_profile is not None:
        raw_profile = base_profile
        profile_src = "base"
    elif local_profile is not None:
        raw_profile = local_profile
        profile_src = "first-init" if has_base_ref else "working_tree"
    else:
        raw_profile = {}
        profile_src = "missing"
    profile_cfg, profile_warnings = validate_profile_dict(raw_profile)
    profile = _deep_merge(_deep_merge(DEFAULT_PROFILE, raw_profile), profile_cfg.to_dict())

    read_from_base = profile_cfg.review.read_policy_from_base
    base_sha = get_ref_sha(repo_root, base_ref) if (has_base_ref and base_ref) else None

    arch_text, arch_src = _read_policy_text(repo_root, ARCH_REL_PATH, base_ref, read_from_base)
    idx_text, idx_src = _read_policy_text(repo_root, RULES_INDEX_REL_PATH, base_ref, read_from_base)
    dism_text, dism_src = _read_policy_text(repo_root, DISMISSED_REL_PATH, base_ref, read_from_base)
    arch_data = _safe_load_yaml(arch_text)
    arch_warnings = validate_architecture_dict(arch_data)
    idx_data = _safe_load_yaml(idx_text)
    idx_warnings = validate_rules_index_dict(idx_data)

    sources = {s for s in (profile_src, arch_src, idx_src, dism_src) if s != "missing"}
    if "base" in sources and base_ref:
        short_sha = base_sha[:8] if base_sha else "unknown"
        policy_source = f"base:{base_ref} ({short_sha})"
    elif "first-init" in sources:
        policy_source = "working_tree (first-init)"
    elif base_ref is None:
        policy_source = "working_tree (no-base)"
    else:
        policy_source = "working_tree (first-init)"

    # Detect SEC-1 warning: policy files modified in current diff
    policy_files = {
        PROFILE_REL_PATH,
        ARCH_REL_PATH,
        RULES_INDEX_REL_PATH,
        DISMISSED_REL_PATH,
        PATTERNS_SINGLE_REL_PATH,
    }
    patterns_prefix = f"{PATTERNS_DIR_REL}/"
    semgrep_prefix = ".veriloop/semgrep/"
    modified_policy = sorted(
        p
        for p in (changed_paths or set())
        if to_posix(p) in policy_files
        or to_posix(p).startswith(patterns_prefix)
        or to_posix(p).startswith(semgrep_prefix)
    )

    # Load CODEOWNERS (for team tier routing slot)
    codeowners_path = profile_cfg.team.codeowners_path
    co_text, _ = _read_policy_text(repo_root, codeowners_path, base_ref, read_from_base)
    codeowners_rules = parse_codeowners(co_text)

    return PolicyBundle(
        repo_root=repo_root,
        profile=profile,
        architecture=arch_data,
        rules_index=idx_data,
        dismissed_entries=parse_dismissed_md(dism_text),
        policy_source=policy_source,
        base_ref=base_ref,
        base_sha=base_sha,
        profile_source=profile_src,
        policy_modified_in_diff=modified_policy,
        codeowners_rules=codeowners_rules,
        profile_cfg=profile_cfg,
        config_warnings=profile_warnings + arch_warnings + idx_warnings,
    )
