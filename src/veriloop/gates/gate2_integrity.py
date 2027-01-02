"""Gate 2: Protected paths (SEC-1) and smart test integrity / anti-cheat guard (RUN-4)."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from veriloop.config import (
    DEFAULT_FORBID_SKIP_MARKERS,
    DEFAULT_TEST_GLOBS,
    PolicyBundle,
    match_any_glob,
)
from veriloop.gates.base import Finding, GateResult
from veriloop.git_utils import (
    DiffFile,
    get_ci_pr_labels,
    get_ci_pr_text_fields,
    get_commit_messages,
    get_dirty_paths,
    get_merge_base,
    read_file_at_ref,
    ref_exists,
)

_ARCH_BRACKET_TAGS = ("[arch-change]", "[guardrail-update]")
_ARCH_PR_LABELS = frozenset({"arch-change", "guardrail-update", "[arch-change]", "[guardrail-update]"})
_TEST_BRACKET_TAGS = ("[test-update]",)
_TEST_PR_LABELS = frozenset({"test-update", "[test-update]"})
_APPEND_ONLY_BRACKET_TAGS = ("[append-only-override]",)
_APPEND_ONLY_PR_LABELS = frozenset({"append-only-override", "[append-only-override]"})

_ASSERTION_RE = re.compile(
    r"(?:\bassert\b|\bassertEqual\b|\bassertNotEqual\b|\bassertTrue\b|\bassertFalse\b|"
    r"\bassertRaises\b|\bpytest\.raises\b|\bexpect\s*\(|\bAssert\.\w+|\bassertThat\s*\(|"
    r"\bt\.(?:Error|Errorf|Fatal|Fatalf)\b|\brequire\.\w+\s*\(|\bassert(?:_eq|_ne)?!\s*\()"
)
_PARAMETRIZE_RE = re.compile(
    r"(?:@pytest\.mark\.parametrize|@ParameterizedTest|\b(?:test|it|describe)\.each\b|"
    r"\bfor\s+_,?\s*\w+\s*:=\s*range\b|\bsubTest\s*\()"
)
_STRONG_ASSERT_RE = re.compile(
    r"(?:\.toBe\s*\(|\.toEqual\s*\(|\.toStrictEqual\s*\(|\bassertEqual\s*\(|"
    r"\bassert\s+[^#\n]+==|\bassert_eq!\s*\()"
)
_WEAK_ASSERT_RE = re.compile(
    r"(?:\.toBeTruthy\s*\(\s*\)|\.toBeDefined\s*\(\s*\)|\bassert\s+[^#\n]+\bis\s+not\s+None\b|"
    r"\bassert\s+True\b|\bassertTrue\s*\(\s*true\s*\))"
)
_ESCAPE_HATCH_RE = re.compile(
    r"(?:eslint-disable|@ts-ignore|@ts-nocheck|#\s*noqa\b|#\s*type:\s*ignore\b|"
    r"@SuppressWarnings|//\s*nolint\b|#\[allow\()"
)


def _has_tag(texts: list[str], tags: tuple[str, ...]) -> bool:
    joined = "\n".join(texts).lower()
    return any(tag.lower() in joined for tag in tags)


def _strip_code_noise(line: str, *, preserve_rust_attr: bool = False) -> str:
    """Strip quoted string literals and comments so markers inside prose/strings do not false-positive."""
    stripped = line.lstrip()
    if stripped.startswith("/*") or stripped.startswith("*"):
        return ""
    out: list[str] = []
    i = 0
    n = len(line)
    quote: str | None = None
    while i < n:
        ch = line[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
                out.append(" ")
            i += 1
            continue
        if ch in ('"', "'", "`"):
            quote = ch
            out.append(" ")
            i += 1
            continue
        if ch == "/" and i + 1 < n:
            nxt = line[i + 1]
            if nxt == "/":
                break
            if nxt == "*":
                end = line.find("*/", i + 2)
                if end == -1:
                    break
                out.append(" ")
                i = end + 2
                continue
        if ch == "#":
            if preserve_rust_attr and i + 1 < n and line[i + 1] == "[":
                out.append(ch)
                i += 1
                continue
            break
        out.append(ch)
        i += 1
    return "".join(out)


def _matches_skip_marker(line_text: str, marker: str) -> bool:
    """Match a skip marker safely on code outside comments and string literals."""
    if not marker:
        return False
    cleaned = _strip_code_noise(line_text, preserve_rust_attr=(marker == "#[ignore]"))
    if not cleaned.strip():
        return False
    if marker[0].isalnum() or marker[0] == "_":
        return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(marker)}", cleaned))
    return marker in cleaned


_UNITTEST_STRONG_METHODS = frozenset(
    {
        "assertEqual",
        "assertNotEqual",
        "assertAlmostEqual",
        "assertNotAlmostEqual",
        "assertIn",
        "assertNotIn",
        "assertRaises",
        "assertRaisesRegex",
        "assertDictEqual",
        "assertListEqual",
        "assertTupleEqual",
        "assertSetEqual",
        "assertSequenceEqual",
        "assertMultiLineEqual",
        "assertCountEqual",
        "assertRegex",
        "assertNotRegex",
        "assertGreater",
        "assertGreaterEqual",
        "assertLess",
        "assertLessEqual",
        "assertIsInstance",
        "assertNotIsInstance",
        "assertIs",
        "assertIsNot",
    }
)


@dataclass
class _PyAssertStats:
    strong: int = 0
    weak: int = 0
    tautology: int = 0
    weak_lines: list[int] = field(default_factory=list)


def _is_none_const(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _is_truthy_const(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and bool(node.value)


def _classify_py_expr_strength(expr: ast.AST) -> str:
    """Classify a Python `assert <expr>` into `tautology`, `weak`, `strong`, or `neutral`."""
    if _is_truthy_const(expr):
        return "tautology"
    if isinstance(expr, ast.Compare):
        if len(expr.ops) == 1:
            op = expr.ops[0]
            comp = expr.comparators[0]
            if isinstance(op, (ast.IsNot, ast.NotEq)) and (
                _is_none_const(comp) or _is_none_const(expr.left)
            ):
                return "weak"
        return "strong"
    if isinstance(expr, ast.BoolOp):
        parts = [_classify_py_expr_strength(v) for v in expr.values]
        if "strong" in parts:
            return "strong"
        if all(p == "tautology" for p in parts):
            return "tautology"
        if "weak" in parts:
            return "weak"
        return "neutral"
    if isinstance(expr, ast.Call):
        func = expr.func
        fname = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")
        if fname in ("isinstance", "issubclass", "any", "all"):
            return "strong"
    return "neutral"


def _collect_py_func_asserts(source: str) -> dict[str, _PyAssertStats] | None:
    """Parse Python test source and return per-function assertion strength statistics."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None

    stats_by_func: dict[str, _PyAssertStats] = {}

    def _record_stmt(node: ast.AST, bucket: _PyAssertStats) -> None:
        if isinstance(node, ast.Assert):
            kind = _classify_py_expr_strength(node.test)
            if kind == "strong":
                bucket.strong += 1
            elif kind == "tautology":
                bucket.tautology += 1
                bucket.weak_lines.append(getattr(node, "lineno", 1))
            elif kind == "weak":
                bucket.weak += 1
                bucket.weak_lines.append(getattr(node, "lineno", 1))
            return
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                attr = func.attr
                if attr in _UNITTEST_STRONG_METHODS:
                    bucket.strong += 1
                elif attr == "raises" and isinstance(func.value, ast.Name) and func.value.id == "pytest":
                    bucket.strong += 1
                elif attr == "assertIsNotNone":
                    bucket.weak += 1
                    bucket.weak_lines.append(getattr(node, "lineno", 1))
                elif attr == "assertTrue" and node.args and _is_truthy_const(node.args[0]):
                    bucket.tautology += 1
                    bucket.weak_lines.append(getattr(node, "lineno", 1))
                elif attr == "assertFalse" and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value is False:
                    bucket.tautology += 1
                    bucket.weak_lines.append(getattr(node, "lineno", 1))

    def _walk_body(nodes: list[ast.AST], bucket: _PyAssertStats) -> None:
        for stmt in nodes:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            for child in ast.walk(stmt):
                if isinstance(child, (ast.Assert, ast.Call)):
                    _record_stmt(child, bucket)

    def _visit_scope(body: list[ast.AST], prefix: str) -> None:
        mod_bucket = stats_by_func.setdefault(prefix or "<module>", _PyAssertStats())
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                cls_prefix = f"{prefix}.{stmt.name}" if prefix else stmt.name
                _visit_scope(stmt.body, cls_prefix)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_name = f"{prefix}.{stmt.name}" if prefix else stmt.name
                fn_bucket = stats_by_func.setdefault(fn_name, _PyAssertStats())
                _walk_body(stmt.body, fn_bucket)
                # Also capture nested helper functions inside tests under their own qualified key
                for inner in stmt.body:
                    if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        inner_name = f"{fn_name}.{inner.name}"
                        inner_bucket = stats_by_func.setdefault(inner_name, _PyAssertStats())
                        _walk_body(inner.body, inner_bucket)
            else:
                for child in ast.walk(stmt):
                    if isinstance(child, (ast.Assert, ast.Call)):
                        _record_stmt(child, mod_bucket)

    _visit_scope(tree.body, "")
    return stats_by_func


def _detect_python_ast_weakening(
    base_source: str,
    head_source: str,
    added_line_numbers: set[int],
) -> tuple[bool, int | None, str | None]:
    """Compare per-function AST assertion strength between base and head Python test files.

    Returns `(used_ast, weakening_line, function_name)`. When `used_ast` is False,
    caller should fall back to diff-based net-delta heuristic.
    """
    base_stats = _collect_py_func_asserts(base_source)
    head_stats = _collect_py_func_asserts(head_source)
    if base_stats is None or head_stats is None:
        return False, None, None

    # 1. Per-function comparison for functions present in both base and head
    for fn_name, b_st in base_stats.items():
        h_st = head_stats.get(fn_name)
        if h_st is None:
            continue
        b_weak_total = b_st.weak + b_st.tautology
        h_weak_total = h_st.weak + h_st.tautology
        if h_st.strong < b_st.strong and h_weak_total > b_weak_total:
            added_weak = [ln for ln in h_st.weak_lines if ln in added_line_numbers]
            target_line = added_weak[0] if added_weak else (h_st.weak_lines[0] if h_st.weak_lines else 1)
            return True, target_line, fn_name

    # 2. Fallback when test functions were renamed/replaced: compare removed vs added functions
    removed_strong = sum(st.strong for fn, st in base_stats.items() if fn not in head_stats)
    added_fn_strong = sum(st.strong for fn, st in head_stats.items() if fn not in base_stats)
    added_fn_weak_lines = [
        ln
        for fn, st in head_stats.items()
        if fn not in base_stats
        for ln in st.weak_lines
    ]
    if removed_strong > added_fn_strong and added_fn_weak_lines:
        added_weak = [ln for ln in added_fn_weak_lines if ln in added_line_numbers]
        target_line = added_weak[0] if added_weak else added_fn_weak_lines[0]
        return True, target_line, None

    return True, None, None


def run_gate2(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    base_ref: str | None = None,
) -> GateResult:
    """Execute Gate 2: SEC-1 protected path enforcement + RUN-4 test anti-cheat."""
    gate_name = "gate-2-integrity"
    findings: list[Finding] = []

    text_sources = get_commit_messages(repo_root, base_ref) + get_ci_pr_text_fields()
    pr_labels_lower = {lbl.strip().lower() for lbl in get_ci_pr_labels()}
    dirty_paths = get_dirty_paths(repo_root)
    diff_base_resolved = False
    diff_base: str | None = None

    def _get_diff_base() -> str | None:
        nonlocal diff_base_resolved, diff_base
        if not diff_base_resolved:
            diff_base_resolved = True
            if base_ref and ref_exists(repo_root, base_ref):
                diff_base = get_merge_base(repo_root, base_ref, "HEAD") or base_ref
        return diff_base

    has_arch_tag = _has_tag(text_sources, _ARCH_BRACKET_TAGS) or bool(pr_labels_lower & _ARCH_PR_LABELS)
    has_test_tag = _has_tag(text_sources, _TEST_BRACKET_TAGS) or bool(pr_labels_lower & _TEST_PR_LABELS)
    has_append_only_tag = _has_tag(text_sources, _APPEND_ONLY_BRACKET_TAGS) or bool(
        pr_labels_lower & _APPEND_ONLY_PR_LABELS
    )

    hard_deny = policy.hard_deny_paths
    warn_on_edit = policy.warn_on_edit_paths
    raw_append_only = (policy.architecture or {}).get("protected_paths", {}).get("append_only_paths") or []
    append_only_paths = [str(p) for p in raw_append_only] if isinstance(raw_append_only, list) else []

    test_cfg = (policy.architecture or {}).get("test_integrity", {}) or {}
    test_enabled = bool(test_cfg.get("enabled", True))
    block_deleted_tests = bool(test_cfg.get("block_deleted_tests_without_tag", True))
    test_globs = [str(g) for g in test_cfg.get("test_globs", [])] or list(DEFAULT_TEST_GLOBS)
    skip_markers = sorted(
        [str(m) for m in test_cfg.get("forbid_skip_markers", [])] or list(DEFAULT_FORBID_SKIP_MARKERS),
        key=len,
        reverse=True,
    )
    max_escape_hatches = int(test_cfg.get("max_escape_hatch_additions", 2))

    escape_hatch_hits: list[tuple[str, int, str]] = []

    for diff_file in changes:
        path = diff_file.path
        old_path = diff_file.old_path
        owners = policy.resolve_owners(path)
        is_dirty = path in dirty_paths
        any_dirty = is_dirty or (old_path is not None and old_path in dirty_paths)
        candidate_paths = [p for p in (path, old_path) if p]

        # 1. Protected paths (SEC-1: NO CLI bypass; uncommitted edits & renames ALWAYS checked)
        matched_hard = [p for p in candidate_paths if match_any_glob(p, hard_deny)]
        matched_warn = [
            p
            for p in candidate_paths
            if match_any_glob(p, warn_on_edit)
            or (
                policy.tier == "team"
                and policy.profile_cfg.team.require_pr_for_rule_changes
                and p.startswith(".veriloop/")
            )
        ]
        if matched_hard:
            prot_target = (
                f"{old_path} -> {path}" if (diff_file.status == "R" and old_path) else matched_hard[0]
            )
            if not any_dirty and has_arch_tag:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="integrity:protected-path-authorized",
                        level="WARNING",
                        file=path,
                        line=1,
                        message=(
                            f"Protected policy/CI file '{prot_target}' modified with explicit commit/PR intent tag."
                        ),
                        remediation_hint=(
                            "Verify this policy change during human sign-off. Per SEC-1, review still "
                            "executes against the base branch policy."
                        ),
                        related_docs=[".veriloop/arch/architecture.yaml"],
                        escalate_to_signoff=True,
                        owners=owners,
                    )
                )
            else:
                reason = (
                    "Working tree has uncommitted edits to a protected file (commit intent tags cannot excuse uncommitted edits)."
                    if any_dirty
                    else "No bracketed [arch-change] or [guardrail-update] intent tag found in commits/PR text, nor matching PR label."
                )
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="integrity:protected-path-edit",
                        level="ERROR",
                        file=path,
                        line=1,
                        message=f"Unauthorized edit to protected file '{prot_target}'. {reason}",
                        remediation_hint=(
                            "Revert edits to protected policy/CI files if unintended. If this change is "
                            "explicitly approved by a human, commit it with `[arch-change]` or "
                            "`[guardrail-update]` in the commit message (or add the `arch-change` / "
                            "`guardrail-update` PR label)."
                        ),
                        related_docs=[".veriloop/arch/architecture.yaml"],
                        escalate_to_signoff=True,
                        owners=owners,
                    )
                )
        elif matched_warn:
            warn_target = (
                f"{old_path} -> {path}" if (diff_file.status == "R" and old_path) else matched_warn[0]
            )
            findings.append(
                Finding(
                    gate=gate_name,
                    rule_id="integrity:warn-on-edit",
                    level="WARNING",
                    file=path,
                    line=1,
                    message=f"Sensitive rule/lock file '{warn_target}' was modified.",
                    remediation_hint="Confirm this change intentionally belongs to the task during sign-off.",
                    related_docs=[matched_warn[0]],
                    escalate_to_signoff=True,
                    owners=owners,
                )
            )

        # 1b. Append-only paths: disallow M/D/R on base-existing files without [append-only-override]
        if append_only_paths and diff_file.status not in ("A", "?"):
            matched_ao = match_any_glob(path, append_only_paths) or (
                diff_file.old_path is not None and match_any_glob(diff_file.old_path, append_only_paths)
            )
            if matched_ao:
                ao_dirty = is_dirty or (
                    diff_file.old_path is not None and diff_file.old_path in dirty_paths
                )
                ao_target = (
                    f"{diff_file.old_path} -> {path}"
                    if diff_file.status == "R" and diff_file.old_path
                    else path
                )
                if not ao_dirty and has_append_only_tag:
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="integrity:append-only-override",
                            level="WARNING",
                            file=path,
                            line=1,
                            message=(
                                f"Append-only file '{ao_target}' ({diff_file.status}) modified with "
                                "explicit [append-only-override] intent tag."
                            ),
                            remediation_hint=(
                                "Verify during human sign-off that altering this append-only artifact "
                                "is safe for already-deployed consumers/environments."
                            ),
                            related_docs=[".veriloop/arch/architecture.yaml"],
                            escalate_to_signoff=True,
                            owners=owners,
                        )
                    )
                else:
                    ao_reason = (
                        "Working tree has uncommitted edits to an append-only file "
                        "(commit intent tags cannot excuse uncommitted edits)."
                        if ao_dirty
                        else "No committed [append-only-override] tag or exact `append-only-override` PR label found."
                    )
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="integrity:append-only-violation",
                            level="ERROR",
                            file=path,
                            line=1,
                            message=f"Append-only file '{ao_target}' cannot be modified/deleted/renamed. {ao_reason}",
                            remediation_hint=(
                                "Add a new versioned file instead of editing/deleting/renaming an existing "
                                "append-only artifact. If an override is genuinely approved, commit with "
                                "`[append-only-override]` (or add the `append-only-override` PR label); "
                                "`[arch-change]` / `[guardrail-update]` do not override append-only paths."
                            ),
                            related_docs=[".veriloop/arch/architecture.yaml"],
                            escalate_to_signoff=True,
                            owners=owners,
                        )
                    )

        # Collect linter escape hatch additions across all non-doc files
        if not path.endswith(".md"):
            for lineno, line_text in diff_file.added_lines:
                if _ESCAPE_HATCH_RE.search(line_text):
                    escape_hatch_hits.append((path, lineno, line_text.strip()))

        # 2. Smart test integrity (RUN-4)
        path_is_test = match_any_glob(path, test_globs)
        old_is_test = bool(old_path and match_any_glob(old_path, test_globs))
        if not test_enabled or (not path_is_test and not old_is_test):
            continue

        if diff_file.is_deleted or (old_is_test and not path_is_test):
            del_label = (
                f"{old_path} -> {path}" if (old_is_test and not path_is_test and old_path) else path
            )
            if not any_dirty and has_test_tag:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="integrity:deleted-test-authorized",
                        level="WARNING",
                        file=path,
                        line=1,
                        message=f"Test file '{del_label}' deleted/removed with [test-update] intent tag.",
                        remediation_hint="Confirm during sign-off that removed test coverage is replaced or obsolete.",
                        escalate_to_signoff=True,
                        owners=owners,
                    )
                )
            elif not block_deleted_tests:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="integrity:deleted-test-warning",
                        level="WARNING",
                        file=path,
                        line=1,
                        message=(
                            f"Test file '{del_label}' was deleted/removed without [test-update] tag "
                            "(downgraded to WARNING per block_deleted_tests_without_tag=false)."
                        ),
                        remediation_hint="Confirm during sign-off that deleted test coverage is no longer needed.",
                        escalate_to_signoff=True,
                        owners=owners,
                    )
                )
            else:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="integrity:deleted-test-file",
                        level="ERROR",
                        file=path,
                        line=1,
                        message=f"Test file '{del_label}' was deleted/removed without human-approved [test-update] commit/PR tag.",
                        remediation_hint=(
                            "Restore the deleted test file. If removal is genuinely intentional, obtain human "
                            "confirmation and commit with `[test-update]` in the commit message (or add the "
                            "`test-update` PR label)."
                        ),
                        escalate_to_signoff=True,
                        owners=owners,
                    )
                )
            continue

        # Hard ERROR on forbidden skip markers added in test files
        for lineno, line_text in diff_file.added_lines:
            for marker in skip_markers:
                if _matches_skip_marker(line_text, marker):
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id="integrity:forbidden-skip-marker",
                            level="ERROR",
                            file=path,
                            line=lineno,
                            message=f"Forbidden test skip marker '{marker}' added in '{path}:{lineno}'.",
                            remediation_hint=(
                                "Remove the skip marker and fix the underlying test or implementation instead "
                                "of bypassing test execution."
                            ),
                            escalate_to_signoff=False,
                            owners=owners,
                        )
                    )
                    break

        # RUN-4 smart refactor vs assertion weakening warnings (ignore strings & comments)
        cleaned_deleted = [(ln, _strip_code_noise(txt)) for ln, txt in diff_file.deleted_lines]
        cleaned_added = [(ln, _strip_code_noise(txt)) for ln, txt in diff_file.added_lines]
        deleted_asserts = sum(1 for _, txt in cleaned_deleted if _ASSERTION_RE.search(txt))
        added_asserts = sum(1 for _, txt in cleaned_added if _ASSERTION_RE.search(txt))
        added_parametrize = any(_PARAMETRIZE_RE.search(txt) for _, txt in cleaned_added)

        if deleted_asserts >= 2 and added_asserts < deleted_asserts * 0.7:
            first_line = diff_file.added_lines[0][0] if diff_file.added_lines else 1
            if added_parametrize:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="integrity:parametrized-test-refactor",
                        level="WARNING",
                        file=path,
                        line=first_line,
                        message=(
                            f"Test assertions dropped ({deleted_asserts} removed -> {added_asserts} added) "
                            "alongside parametrization markup; likely refactor."
                        ),
                        remediation_hint=(
                            "Verify during sign-off that every original assertion case is covered by the "
                            "parametrized test table."
                        ),
                        escalate_to_signoff=True,
                        owners=owners,
                    )
                )
            else:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="integrity:assertion-count-drop",
                        level="WARNING",
                        file=path,
                        line=first_line,
                        message=(
                            f"Net test assertions dropped >30% ({deleted_asserts} removed -> {added_asserts} added) "
                            f"in '{path}'."
                        ),
                        remediation_hint=(
                            "Ensure deleted assertions were not dropped to hide regressions; restore assertions "
                            "or document why in sign-off."
                        ),
                        escalate_to_signoff=True,
                        owners=owners,
                    )
                )

        weakening_line: int | None = None
        weakening_fn: str | None = None
        used_ast_weakening = False

        if path.endswith(".py") and diff_file.status in ("M", "R"):
            resolved_diff_base = _get_diff_base()
            if resolved_diff_base:
                lookup_path = (
                    diff_file.old_path if (diff_file.status == "R" and diff_file.old_path) else path
                )
                base_src = read_file_at_ref(repo_root, resolved_diff_base, lookup_path)
                head_file = repo_root / path
                if base_src is not None and head_file.is_file():
                    try:
                        head_src = head_file.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        head_src = None
                    if head_src is not None:
                        added_ln_set = {ln for ln, _ in diff_file.added_lines}
                        used_ast_weakening, weakening_line, weakening_fn = _detect_python_ast_weakening(
                            base_src, head_src, added_ln_set
                        )

        if not used_ast_weakening:
            deleted_strong = sum(1 for _, txt in cleaned_deleted if _STRONG_ASSERT_RE.search(txt))
            added_strong = sum(1 for _, txt in cleaned_added if _STRONG_ASSERT_RE.search(txt))
            weak_lines = [ln for ln, txt in cleaned_added if _WEAK_ASSERT_RE.search(txt)]
            if deleted_strong > added_strong and weak_lines:
                weakening_line = weak_lines[0]

        if weakening_line is not None:
            fn_note = f" in `{weakening_fn}`" if weakening_fn else ""
            findings.append(
                Finding(
                    gate=gate_name,
                    rule_id="integrity:assertion-weakening",
                    level="WARNING",
                    file=path,
                    line=weakening_line,
                    message=(
                        f"Possible assertion weakening{fn_note} in '{path}:{weakening_line}': exact/value "
                        "assertions dropped while broad existence/tautology assertions were added."
                    ),
                    remediation_hint=(
                        "Prefer exact value/equality assertions (`assertEqual`, `==`, `toBe`, `toEqual`) "
                        "over broad checks like `toBeTruthy()` or `assert True`."
                    ),
                    escalate_to_signoff=True,
                    owners=owners,
                )
            )

    if len(escape_hatch_hits) > max_escape_hatches:
        first_file, first_line, _ = escape_hatch_hits[0]
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="integrity:escape-hatch-threshold",
                level="WARNING",
                file=first_file,
                line=first_line,
                message=(
                    f"Added {len(escape_hatch_hits)} linter/type-check suppression comments "
                    f"(threshold: {max_escape_hatches})."
                ),
                remediation_hint=(
                    "Fix the root lint/type issue instead of adding `# noqa`, `# type: ignore`, "
                    "`eslint-disable`, or `@SuppressWarnings`."
                ),
                escalate_to_signoff=True,
                metadata={"hits": [{"file": f, "line": ln} for f, ln, _ in escape_hatch_hits]},
            )
        )

    errors = sum(1 for f in findings if f.level == "ERROR")
    warnings = sum(1 for f in findings if f.level == "WARNING")
    status = "fail" if errors else ("warn" if warnings else "pass")
    return GateResult(
        gate=gate_name,
        status=status,
        findings=findings,
        summary=f"Checked protected paths & test integrity: {errors} error(s), {warnings} warning(s).",
        metadata={
            "policy_modified_in_diff": policy.policy_modified_in_diff,
            "escape_hatch_additions": len(escape_hatch_hits),
        },
    )
