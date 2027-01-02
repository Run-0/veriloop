"""Gate 6: Deterministic documentation dead-path scan, AGENTS.md budget, and _index.yaml sync_docs."""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Any

from veriloop.config import PolicyBundle, match_any_glob, match_glob
from veriloop.constants import REPORTS_DIR_REL
from veriloop.gates.base import Finding, GateResult
from veriloop.git_utils import DiffFile, list_top_level_dirs, list_tracked_and_untracked_files, to_posix

DEFAULT_DOC_CHECK_PATHS: tuple[str, ...] = (
    "AGENTS.md",
    "docs/**/*.md",
    ".veriloop/**/*.md",
)
DEFAULT_DOC_IGNORE_PATHS: tuple[str, ...] = (
    f"{REPORTS_DIR_REL}/**",
    "node_modules/**",
    ".git/**",
    "dist/**",
    "build/**",
    "target/**",
)
DEFAULT_AGENTS_MAX_LINES = 100
DEFAULT_AGENTS_MAX_BYTES = 4096

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_BACKTICK_SPAN_RE = re.compile(r"`([^`\n]+)`")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_FILE_EXT_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9_-]{0,9}$")
_LINE_SUFFIX_RE = re.compile(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)$")

_NON_PATH_PREFIXES: tuple[str, ...] = (
    "application/",
    "text/",
    "image/",
    "audio/",
    "video/",
    "multipart/",
    "font/",
    "utf-",
    "iso-",
    "feat/",
    "fix/",
    "chore/",
    "exp/",
    "release/",
    "hotfix/",
    "origin/",
    "refs/",
)
_PLACEHOLDER_SEGMENTS: frozenset[str] = frozenset(
    {"foo", "bar", "baz", "qux", "example", "xxx", "yyy", "path", "to", "your-repo", "my-app"}
)
_FORBIDDEN_PATH_CHARS = set(" \t*?<>\"'|{}()=;,@~$`!")


def _strip_html_comments_preserving_lines(text: str) -> str:
    def _repl(m: re.Match[str]) -> str:
        return "\n" * m.group(0).count("\n")

    return re.sub(r"<!--[\s\S]*?-->", _repl, text)


def _has_placeholder(token: str) -> bool:
    if "..." in token or "YOUR_" in token or "MY_" in token:
        return True
    segs = [s.lower() for s in token.strip("/").split("/") if s]
    if len(segs) >= 2 and segs[0] == "path" and segs[1] == "to":
        return True
    return any(s in _PLACEHOLDER_SEGMENTS or s.startswith("your-") or s.startswith("my-") for s in segs)


def _normalize_md_link_target(raw: str) -> str | None:
    target = raw.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()
    if not target or target.startswith("#") or _SCHEME_RE.match(target):
        return None
    target = target.split("#", 1)[0].split("?", 1)[0].strip()
    if not target:
        return None
    if any(ch in _FORBIDDEN_PATH_CHARS for ch in target) or _has_placeholder(target):
        return None
    return target


def _normalize_backtick_path(raw: str, known_top_dirs: set[str]) -> str | None:
    token = raw.strip().rstrip(".,;:")
    if not token or "/" not in token:
        return None
    token = _LINE_SUFFIX_RE.sub("", token)
    if not token or _SCHEME_RE.match(token):
        return None
    if any(ch in _FORBIDDEN_PATH_CHARS for ch in token):
        return None
    if token.startswith(("/", "-", "~")) or token.startswith(".."):
        return None
    cand = token[2:] if token.startswith("./") else token
    low = cand.lower()
    if any(low.startswith(pref) for pref in _NON_PATH_PREFIXES):
        return None
    if _has_placeholder(cand):
        return None
    first_seg = cand.split("/", 1)[0]
    if first_seg not in known_top_dirs:
        return None
    if cand.startswith(f"{REPORTS_DIR_REL}/"):
        return None
    # Require either explicit directory slash or valid-looking file extension
    if not (cand.endswith("/") or _FILE_EXT_RE.search(cand)):
        return None
    return cand.rstrip("/")


def extract_dead_paths_in_markdown(
    repo_root: Path,
    doc_rel_path: str,
    text: str,
    *,
    known_top_dirs: set[str],
    check_backtick_paths: bool = True,
) -> list[tuple[int, str, str]]:
    """Return list of `(line_no, raw_ref, resolved_rel_path)` for missing repo targets."""
    cleaned = _strip_html_comments_preserving_lines(text)
    doc_dir = posixpath.dirname(to_posix(doc_rel_path))
    dead: list[tuple[int, str, str]] = []
    seen_on_file: set[tuple[int, str]] = set()

    fence_char: str | None = None
    fence_len = 0

    for lineno, line in enumerate(cleaned.splitlines(), start=1):
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if fence_char is None:
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and line.strip() == marker:
                fence_char = None
                fence_len = 0
            continue
        if fence_char is not None:
            continue

        # 1. Explicit Markdown links `[text](target)`
        for m in _MD_LINK_RE.finditer(line):
            raw_target = m.group(1)
            norm = _normalize_md_link_target(raw_target)
            if not norm:
                continue
            if norm.startswith("/"):
                resolved = norm.lstrip("/")
            else:
                resolved = posixpath.normpath(posixpath.join(doc_dir, norm)) if doc_dir else posixpath.normpath(norm)
            if resolved.startswith(".."):
                key = (lineno, resolved)
                if key not in seen_on_file:
                    seen_on_file.add(key)
                    dead.append((lineno, raw_target, resolved))
                continue
            if resolved.startswith(f"{REPORTS_DIR_REL}/"):
                continue
            if not (repo_root / resolved).exists():
                key = (lineno, resolved)
                if key not in seen_on_file:
                    seen_on_file.add(key)
                    dead.append((lineno, raw_target, resolved))

        # 2. Inline backtick repo-relative paths (outside Markdown link targets)
        if check_backtick_paths:
            line_no_links = _MD_LINK_RE.sub(" ", line)
            for bm in _BACKTICK_SPAN_RE.finditer(line_no_links):
                raw_tok = bm.group(1)
                cand = _normalize_backtick_path(raw_tok, known_top_dirs)
                if not cand:
                    continue
                resolved = posixpath.normpath(cand)
                if resolved.startswith(".."):
                    continue
                if not (repo_root / resolved).exists():
                    key = (lineno, resolved)
                    if key not in seen_on_file:
                        seen_on_file.add(key)
                        dead.append((lineno, raw_tok, resolved))

    return dead


def collect_known_top_dirs(repo_root: Path, policy: PolicyBundle | None) -> set[str]:
    dirs = set(list_top_level_dirs(repo_root))
    dirs.update({".veriloop", ".github", ".claude-plugin"})
    if policy and policy.architecture:
        reg = policy.architecture.get("registered_top_dirs")
        if isinstance(reg, list):
            for d in reg:
                name = str(d).strip().strip("/")
                if name:
                    dirs.add(name)
    return dirs


def normalize_backtick_mode(raw: Any, default: str = "maps") -> str:
    """Normalize `doc_guard.check_backtick_paths` to `'maps' | 'all' | 'off'`."""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return "all" if raw else "off"
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in ("maps", "all", "off"):
            return val
        if val in ("none", "false"):
            return "off"
        if val == "true":
            return "all"
    return default


def _should_check_backticks_for_doc(doc_rel: str, mode: str) -> bool:
    if mode == "all":
        return True
    if mode == "off":
        return False
    posix = to_posix(doc_rel)
    return posix == "AGENTS.md" or posix.startswith(".veriloop/")


def scan_docs_hygiene(
    repo_root: Path,
    policy: PolicyBundle | None,
    *,
    target_docs: list[str],
    check_agents_budget: bool = True,
    agents_max_lines: int = DEFAULT_AGENTS_MAX_LINES,
    agents_max_bytes: int = DEFAULT_AGENTS_MAX_BYTES,
    check_backtick_paths: bool | str = "maps",
    level: str = "WARNING",
    gate_name: str = "gate-6-docs",
) -> list[Finding]:
    """Scan selected Markdown files for dead links/paths and check AGENTS.md size budget."""
    findings: list[Finding] = []
    known_top_dirs = collect_known_top_dirs(repo_root, policy)
    bt_mode = normalize_backtick_mode(check_backtick_paths)

    # 1. AGENTS.md budget check
    if check_agents_budget:
        agents_file = repo_root / "AGENTS.md"
        if agents_file.is_file():
            try:
                raw_bytes = agents_file.read_bytes()
            except OSError:
                raw_bytes = b""
            text = raw_bytes.decode("utf-8", errors="replace")
            line_count = len(text.splitlines())
            byte_count = len(raw_bytes)
            if line_count > agents_max_lines or byte_count > agents_max_bytes:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="docs:agents-budget",
                        level=level,
                        file="AGENTS.md",
                        line=1,
                        message=(
                            f"Root `AGENTS.md` exceeds context budget ({line_count} lines / {byte_count} bytes; "
                            f"limit: {agents_max_lines} lines / {agents_max_bytes} bytes)."
                        ),
                        remediation_hint=(
                            "Keep root `AGENTS.md` as a concise map and red-line index; move detailed "
                            "tables or guides into `docs/` or `.veriloop/rules/` and link to them."
                        ),
                        related_docs=["AGENTS.md"],
                        escalate_to_signoff=(level == "WARNING"),
                        owners=policy.resolve_owners("AGENTS.md") if policy else [],
                        metadata={
                            "lines": line_count,
                            "bytes": byte_count,
                            "max_lines": agents_max_lines,
                            "max_bytes": agents_max_bytes,
                        },
                    )
                )

    # 2. Markdown dead links / backtick repo path checks
    for rel in sorted(set(target_docs)):
        full = repo_root / rel
        if not full.is_file():
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        dead_refs = extract_dead_paths_in_markdown(
            repo_root,
            rel,
            text,
            known_top_dirs=known_top_dirs,
            check_backtick_paths=_should_check_backticks_for_doc(rel, bt_mode),
        )
        owners = policy.resolve_owners(rel) if policy else []
        for lineno, raw_ref, resolved in dead_refs:
            findings.append(
                Finding(
                    gate=gate_name,
                    rule_id="docs:dead-path",
                    level=level,
                    file=rel,
                    line=lineno,
                    message=f"Dead path reference `{raw_ref}` (resolved to `{resolved}`) in '{rel}:{lineno}'.",
                    remediation_hint=(
                        f"Update or remove the broken reference `{raw_ref}` in '{rel}:{lineno}' so docs "
                        "stay synchronized with the repository."
                    ),
                    related_docs=[rel],
                    escalate_to_signoff=(level == "WARNING"),
                    owners=owners,
                    metadata={"raw_ref": raw_ref, "resolved_path": resolved},
                )
            )

    return findings


def check_sync_docs(
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    default_level: str = "WARNING",
    strict: bool = False,
    gate_name: str = "gate-6-docs",
) -> list[Finding]:
    """Evaluate `_index.yaml` `sync_docs` declarations against changed files."""
    if not changes:
        return []
    scopes = (policy.rules_index or {}).get("scopes", []) or []
    if not isinstance(scopes, list):
        return []

    changed_paths = [to_posix(c.path) for c in changes]
    changed_set = set(changed_paths)
    changes_by_path = {to_posix(c.path): c for c in changes}
    findings: list[Finding] = []

    for idx, scope in enumerate(scopes):
        if not isinstance(scope, dict):
            continue
        raw_sync = scope.get("sync_docs")
        if not isinstance(raw_sync, list) or not raw_sync:
            continue
        scope_paths = [str(p) for p in (scope.get("paths") or []) if str(p).strip()]
        if not scope_paths:
            continue

        triggered = [p for p in changed_paths if match_any_glob(p, scope_paths)]
        if not triggered:
            continue

        sync_targets = [to_posix(str(d)) for d in raw_sync if str(d).strip()]
        unsynced = [
            sd
            for sd in sync_targets
            if sd not in changed_set and not any(match_glob(cp, sd) for cp in changed_paths)
        ]
        if not unsynced:
            continue

        raw_lvl = str(scope.get("sync_docs_level") or default_level or "WARNING").upper().strip()
        level = raw_lvl if raw_lvl in ("ERROR", "WARNING", "INFO") else "WARNING"
        if strict and level != "ERROR":
            level = "ERROR"

        scope_id = str(scope.get("id") or f"scope-{idx}")
        first_file = triggered[0]
        first_df = changes_by_path.get(first_file)
        first_line = first_df.added_lines[0][0] if (first_df and first_df.added_lines) else 1
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="docs:sync-docs-required",
                level=level,
                file=first_file,
                line=first_line,
                message=(
                    f"Scope '{scope_id}' changed ({', '.join(triggered[:3])}) without updating "
                    f"declared sync_docs: {', '.join(unsynced)}."
                ),
                remediation_hint=(
                    f"Review and synchronize {', '.join(unsynced)} with the changes in "
                    f"{', '.join(triggered[:3])} (declared in `.veriloop/rules/_index.yaml`)."
                ),
                related_docs=[".veriloop/rules/_index.yaml", *unsynced],
                escalate_to_signoff=(level == "WARNING"),
                owners=policy.resolve_owners(first_file),
                metadata={
                    "scope_id": scope_id,
                    "triggered_files": triggered,
                    "unsynced_docs": unsynced,
                },
            )
        )
    return findings


def run_gate6(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    mode: str = "fast",
    all_files: list[str] | None = None,
    strict: bool = False,
) -> GateResult:
    """Execute Gate 6: Doc dead paths, AGENTS.md budget, and `_index.yaml` `sync_docs`."""
    gate_name = "gate-6-docs"
    dg_cfg = (policy.architecture or {}).get("doc_guard") or {}
    if isinstance(dg_cfg, dict) and dg_cfg.get("enabled") is False:
        return GateResult(
            gate=gate_name,
            status="skipped",
            summary="Skipped (doc_guard disabled in architecture.yaml).",
        )

    raw_level = str(dg_cfg.get("level") or "WARNING").upper().strip() if isinstance(dg_cfg, dict) else "WARNING"
    doc_level = raw_level if raw_level in ("ERROR", "WARNING") else "WARNING"
    if strict:
        doc_level = "ERROR"

    raw_sync_lvl = (
        str(dg_cfg.get("sync_docs_level") or "WARNING").upper().strip()
        if isinstance(dg_cfg, dict)
        else "WARNING"
    )
    sync_default_level = raw_sync_lvl if raw_sync_lvl in ("ERROR", "WARNING", "INFO") else "WARNING"

    max_lines = int(dg_cfg.get("agents_md_max_lines") or DEFAULT_AGENTS_MAX_LINES) if isinstance(dg_cfg, dict) else DEFAULT_AGENTS_MAX_LINES
    max_bytes = int(dg_cfg.get("agents_md_max_bytes") or DEFAULT_AGENTS_MAX_BYTES) if isinstance(dg_cfg, dict) else DEFAULT_AGENTS_MAX_BYTES
    check_bt = normalize_backtick_mode(dg_cfg.get("check_backtick_paths") if isinstance(dg_cfg, dict) else None)

    check_paths = (
        [str(p) for p in dg_cfg.get("check_paths") if str(p).strip()]
        if isinstance(dg_cfg, dict) and isinstance(dg_cfg.get("check_paths"), list) and dg_cfg.get("check_paths")
        else list(DEFAULT_DOC_CHECK_PATHS)
    )
    ignore_paths = list(DEFAULT_DOC_IGNORE_PATHS)
    if isinstance(dg_cfg, dict) and isinstance(dg_cfg.get("ignore_paths"), list):
        ignore_paths.extend(str(p) for p in dg_cfg["ignore_paths"] if str(p).strip())

    repo_files = all_files if all_files is not None else list_tracked_and_untracked_files(repo_root)
    changed_non_deleted = [to_posix(c.path) for c in changes if not c.is_deleted]

    def _is_checked_doc(p: str) -> bool:
        return (
            p.lower().endswith(".md")
            and match_any_glob(p, check_paths)
            and not match_any_glob(p, ignore_paths)
        )

    if mode == "full":
        target_docs = [f for f in repo_files if _is_checked_doc(f)]
        check_agents = True
    else:
        target_docs = [f for f in changed_non_deleted if _is_checked_doc(f)]
        check_agents = "AGENTS.md" in changed_non_deleted

    findings: list[Finding] = []
    findings.extend(
        scan_docs_hygiene(
            repo_root,
            policy,
            target_docs=target_docs,
            check_agents_budget=check_agents,
            agents_max_lines=max_lines,
            agents_max_bytes=max_bytes,
            check_backtick_paths=check_bt,
            level=doc_level,
            gate_name=gate_name,
        )
    )
    findings.extend(
        check_sync_docs(
            policy,
            changes,
            default_level=sync_default_level,
            strict=strict,
            gate_name=gate_name,
        )
    )

    errors = sum(1 for f in findings if f.level == "ERROR")
    warnings = sum(1 for f in findings if f.level == "WARNING")
    status = "fail" if errors else ("warn" if warnings else "pass")
    return GateResult(
        gate=gate_name,
        status=status,
        findings=findings,
        summary=(
            f"Checked {len(target_docs)} doc file(s) & sync_docs rules: "
            f"{errors} error(s), {warnings} warning(s)."
        ),
        metadata={
            "checked_doc_count": len(target_docs),
            "checked_agents_budget": check_agents,
            "strict": strict,
        },
    )
