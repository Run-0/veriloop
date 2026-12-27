"""Configuration loading, base-branch policy reading (SEC-1), globs, and CODEOWNERS."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from veriloop.git_utils import get_ref_sha, read_file_at_ref, ref_exists, to_posix

CONFIG_DIR = ".veriloop"
PROFILE_REL_PATH = f"{CONFIG_DIR}/profile.yaml"
ARCH_REL_PATH = f"{CONFIG_DIR}/arch/architecture.yaml"
RULES_INDEX_REL_PATH = f"{CONFIG_DIR}/rules/_index.yaml"
DISMISSED_REL_PATH = f"{CONFIG_DIR}/dismissed.md"
REPORTS_DIR_REL = f"{CONFIG_DIR}/reports"

DEFAULT_HARD_DENY_PATHS: tuple[str, ...] = (
    ".github/workflows/**",
    ".veriloop/semgrep/**",
    ".veriloop/profile.yaml",
    ".veriloop/arch/architecture.yaml",
    ".veriloop/dismissed.md",
    ".veriloop/rules/_index.yaml",
)

DEFAULT_WARN_ON_EDIT_PATHS: tuple[str, ...] = (
    ".veriloop/rules/**",
    ".veriloop/adr/**",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "uv.lock",
    "go.sum",
    "Cargo.lock",
    "pom.xml",
    "build.gradle*",
)

DEFAULT_FORBID_SKIP_MARKERS: tuple[str, ...] = (
    ".skip(",
    "xit(",
    "xdescribe(",
    "@pytest.mark.skip",
    "@Disabled",
    "@Ignore",
    "t.Skip(",
    "#[ignore]",
)

DEFAULT_TEST_GLOBS: tuple[str, ...] = (
    "tests/**",
    "test/**",
    "**/__tests__/**",
    "**/*test*.py",
    "**/*_test.go",
    "**/*.test.ts",
    "**/*.test.tsx",
    "**/*.test.js",
    "**/*.test.jsx",
    "**/*.spec.ts",
    "**/*.spec.tsx",
    "**/*.spec.js",
    "**/*.spec.jsx",
    "**/*Test.java",
    "**/*Test.kt",
)

DEFAULT_PROFILE: dict[str, Any] = {
    "version": 1,
    "tier": "lite",
    "base_branch": "main",
    "review": {
        "quick_mode_max_files": 3,
        "read_policy_from_base": True,
        "max_inline_comments": 10,
        "confidence_inline_threshold": 80,
        "p0_p1_confidence_floor": 65,
        "confidence_collapse_floor": 50,
        "reviewer_cmd": None,
        "falsifier_cmd": None,
    },
    "loop": {
        "max_auto_fix_retries": 3,
        "test_cmd_timeout_sec": 600,
    },
    "team": {
        "codeowners_path": ".github/CODEOWNERS",
        "require_pr_for_rule_changes": True,
    },
}


@lru_cache(maxsize=512)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a POSIX glob pattern with reliable `**` (including zero-segment) matching."""
    pat = to_posix(pattern)
    i = 0
    n = len(pat)
    regex_parts: list[str] = ["^"]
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
                regex_parts.append(f"[{inner}]")
                i = end + 1
        else:
            regex_parts.append(re.escape(ch))
            i += 1
    regex_parts.append("$")
    return re.compile("".join(regex_parts))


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


def parse_dismissed_md(text: str | None, *, today: dt.date | None = None) -> list[DismissedEntry]:
    """Parse structured `.veriloop/dismissed.md` entries."""
    if not text:
        return []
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

    for raw_line in text.splitlines():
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

    @property
    def tier(self) -> str:
        return str(self.profile.get("tier", "lite")).lower()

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
    profile = _deep_merge(DEFAULT_PROFILE, raw_profile)

    read_from_base = bool(profile.get("review", {}).get("read_policy_from_base", True))
    base_sha = get_ref_sha(repo_root, base_ref) if (has_base_ref and base_ref) else None

    arch_text, arch_src = _read_policy_text(repo_root, ARCH_REL_PATH, base_ref, read_from_base)
    idx_text, idx_src = _read_policy_text(repo_root, RULES_INDEX_REL_PATH, base_ref, read_from_base)
    dism_text, dism_src = _read_policy_text(repo_root, DISMISSED_REL_PATH, base_ref, read_from_base)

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
    policy_files = {PROFILE_REL_PATH, ARCH_REL_PATH, RULES_INDEX_REL_PATH, DISMISSED_REL_PATH}
    modified_policy = sorted(p for p in (changed_paths or set()) if to_posix(p) in policy_files)

    # Load CODEOWNERS (for team tier routing slot)
    codeowners_path = str(profile.get("team", {}).get("codeowners_path", ".github/CODEOWNERS"))
    co_text, _ = _read_policy_text(repo_root, codeowners_path, base_ref, read_from_base)
    codeowners_rules = parse_codeowners(co_text)

    return PolicyBundle(
        repo_root=repo_root,
        profile=profile,
        architecture=_safe_load_yaml(arch_text),
        rules_index=_safe_load_yaml(idx_text),
        dismissed_entries=parse_dismissed_md(dism_text),
        policy_source=policy_source,
        base_ref=base_ref,
        base_sha=base_sha,
        profile_source=profile_src,
        policy_modified_in_diff=modified_policy,
        codeowners_rules=codeowners_rules,
    )
