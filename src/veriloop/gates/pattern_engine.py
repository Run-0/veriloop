"""Zero-dependency native pattern rule engine & built-in presets for Gate 5 (`gate-5-rules`)."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from veriloop.config import PolicyBundle, match_any_glob
from veriloop.constants import PATTERNS_DIR_REL, PATTERNS_SINGLE_REL_PATH
from veriloop.gates.base import Finding
from veriloop.git_utils import (
    DiffFile,
    list_files_at_ref,
    list_tracked_and_untracked_files,
    read_file_at_ref,
    ref_exists,
    to_posix,
)

MAX_PATTERN_FILE_BYTES = 512 * 1024

_HASH_COMMENT_EXTS: frozenset[str] = frozenset(
    {".py", ".sh", ".bash", ".zsh", ".yaml", ".yml", ".toml", ".rb", ".r", ".pl"}
)
_C_STYLE_COMMENT_EXTS: frozenset[str] = frozenset(
    {
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".mjs",
        ".cjs",
        ".java",
        ".kt",
        ".kts",
        ".go",
        ".rs",
        ".c",
        ".h",
        ".cpp",
        ".cc",
        ".hpp",
        ".cs",
        ".swift",
        ".scala",
        ".php",
        ".css",
        ".scss",
        ".less",
        ".dart",
    }
)
_MARKUP_COMMENT_EXTS: frozenset[str] = frozenset({".html", ".htm", ".vue", ".svelte", ".xml", ".svg"})

_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_EMBEDDED_CODE_BLOCK_RE = re.compile(
    r"(<(?:script|style)\b[^>]*>)([\s\S]*?)(</(?:script|style)>)", re.IGNORECASE
)

_ALLOWED_RULE_KEYS = frozenset(
    {
        "id",
        "level",
        "scope",
        "paths",
        "exclude_paths",
        "pattern",
        "match_path_only",
        "multiline",
        "dotall",
        "case_insensitive",
        "strip_comments",
        "strip_strings",
        "allow_marker",
        "message",
        "remediation_hint",
        "related_docs",
        "verify_exists",
    }
)
_ALLOWED_PRESET_OBJ_KEYS = frozenset(
    {"name", "level", "paths", "exclude_paths", "scope", "allow_marker"}
)

_SECRETS_DEFAULT_EXCLUDES: tuple[str, ...] = (
    "tests/**",
    "test/**",
    "**/__tests__/**",
    "**/fixtures/**",
)

_SILENT_EXCEPTIONS_DEFAULT_EXCLUDES: tuple[str, ...] = (
    "tests/**",
    "test/**",
    "**/tests/**",
    "**/__tests__/**",
    "src/test/**",
    "**/src/test/**",
)

_C_CATCH_GLOBS: tuple[str, ...] = (
    "**/*.js",
    "**/*.jsx",
    "**/*.ts",
    "**/*.tsx",
    "**/*.mjs",
    "**/*.cjs",
    "**/*.vue",
    "**/*.svelte",
    "**/*.java",
    "**/*.kt",
    "**/*.kts",
    "**/*.cs",
    "**/*.cpp",
    "**/*.c",
)


@dataclass
class PatternRule:
    """Single compiled or compilable pattern rule."""

    rule_id: str
    pattern: str
    level: str = "ERROR"
    scope: str = "added_lines"  # "added_lines" | "file"
    paths: list[str] = field(default_factory=list)
    extra_include_paths: list[str] = field(default_factory=list)
    exclude_paths: list[str] = field(default_factory=list)
    multiline: bool = False
    dotall: bool = False
    case_insensitive: bool = False
    strip_comments: bool = True
    strip_strings: bool = False
    match_path_only: bool = False
    allow_marker: str = "veriloop-allow"
    message: str = "Pattern rule matched."
    remediation_hint: str = "Refactor to comply with the configured pattern rule."
    related_docs: list[str] = field(default_factory=list)
    verify_exists: dict[str, Any] | None = None
    source_file: str = ""
    compiled: re.Pattern[str] | None = None


def _build_preset_rules(
    preset_name: str,
    *,
    level_override: str | None = None,
    scope_override: str | None = None,
    paths_override: list[str] | None = None,
    extra_excludes: list[str] | None = None,
    allow_marker_override: str | None = None,
    source_file: str = "",
) -> list[PatternRule] | None:
    """Build rules for a built-in preset, applying optional overrides safely."""
    extra_excl = list(extra_excludes or [])
    extra_inc = list(paths_override or [])

    if preset_name == "secrets":
        lvl = level_override or "ERROR"
        scp = scope_override or "file"
        excl = list(_SECRETS_DEFAULT_EXCLUDES) + extra_excl
        marker = "" if allow_marker_override is None else allow_marker_override
        specs = [
            (
                "preset:secrets:sk-key",
                r"\bsk-(?:proj|ant|live|svcacct|admin)-[A-Za-z0-9_-]{20,}\b|\bsk_live_[A-Za-z0-9]{20,}\b|\bsk-[A-Za-z0-9]{20,}\b",
                "Potential hardcoded API secret key (`sk-...`) detected.",
            ),
            (
                "preset:secrets:github-token",
                r"\bgh[pousr]_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b",
                "Potential hardcoded GitHub access token detected.",
            ),
            (
                "preset:secrets:aws-access-key",
                r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
                "Potential hardcoded AWS access key ID detected.",
            ),
            (
                "preset:secrets:google-api-key",
                r"\bAIza[0-9A-Za-z_-]{30,}\b",
                "Potential hardcoded Google API key detected.",
            ),
            (
                "preset:secrets:private-key-pem",
                r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY(?: BLOCK)?-----",
                "Hardcoded private key PEM block detected.",
            ),
        ]
        return [
            PatternRule(
                rule_id=rid,
                pattern=pat,
                level=lvl,
                scope=scp,
                extra_include_paths=list(extra_inc),
                exclude_paths=list(excl),
                multiline=False,
                dotall=False,
                strip_comments=False,
                strip_strings=False,
                allow_marker=marker,
                message=msg,
                remediation_hint=(
                    "Remove the hardcoded secret immediately, load it via environment variables "
                    "or a secret manager, and rotate the exposed credential."
                ),
                related_docs=[source_file] if source_file else [],
                source_file=source_file,
            )
            for rid, pat, msg in specs
        ]

    if preset_name == "silent-exceptions":
        lvl = level_override or "WARNING"
        scp = scope_override or "added_lines"
        excl = list(_SILENT_EXCEPTIONS_DEFAULT_EXCLUDES) + extra_excl
        marker = "veriloop-allow" if allow_marker_override is None else allow_marker_override
        return [
            PatternRule(
                rule_id="preset:silent-exceptions:empty-catch",
                pattern=r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}",
                level=lvl,
                scope=scp,
                paths=list(_C_CATCH_GLOBS),
                extra_include_paths=list(extra_inc),
                exclude_paths=list(excl),
                multiline=True,
                dotall=False,
                strip_comments=True,
                strip_strings=False,
                allow_marker=marker,
                message="Empty `catch` block silently swallows exceptions.",
                remediation_hint=(
                    "Log, handle, or rethrow the exception explicitly (or add a `veriloop-allow` "
                    "comment explaining why ignoring it is safe)."
                ),
                related_docs=[source_file] if source_file else [],
                source_file=source_file,
            ),
            PatternRule(
                rule_id="preset:silent-exceptions:python-except-pass",
                pattern=r"^[ \t]*except\b[^\n]*:[ \t]*(?:pass\b|(?:\n[ \t]*)+pass\b)",
                level=lvl,
                scope=scp,
                paths=["**/*.py"],
                extra_include_paths=list(extra_inc),
                exclude_paths=list(excl),
                multiline=True,
                dotall=False,
                strip_comments=True,
                strip_strings=False,
                allow_marker=marker,
                message="Silent `except ...: pass` block swallows exceptions without handling or logging.",
                remediation_hint=(
                    "Narrow the exception type and log or handle the error explicitly (or annotate "
                    "with `# veriloop-allow` if intentional)."
                ),
                related_docs=[source_file] if source_file else [],
                source_file=source_file,
            ),
        ]

    return None


def _blank_preserving_newlines(segment: str) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in segment)


def _utf8_col_to_char_idx(line: str, byte_col: int) -> int:
    """Convert a Python `ast` UTF-8 byte column offset on a single line to a `str` index."""
    encoded = line.encode("utf-8")
    clamped = max(0, min(byte_col, len(encoded)))
    return len(encoded[:clamped].decode("utf-8", errors="ignore"))


_AST_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n|$)")


def _split_ast_lines(text: str) -> list[str]:
    """Split text strictly on CRLF/CR/LF so line indices stay 100% aligned with `ast.parse`."""
    if not text:
        return []
    lines = _AST_LINE_RE.findall(text)
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _split_line_ending(line: str) -> tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n") or line.endswith("\r"):
        return line[:-1], line[-1]
    return line, ""


def _strip_python_docstrings(source: str) -> str:
    """Blank genuine Python docstring spans while preserving exact line numbers and non-docstring strings."""
    has_bom = source.startswith("\ufeff")
    body_src = source[1:] if has_bom else source
    try:
        tree = ast.parse(body_src)
    except (SyntaxError, ValueError):
        return source

    spans: list[tuple[int, int, int, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.body:
                continue
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
                and first.value.lineno is not None
                and first.value.end_lineno is not None
                and first.value.col_offset is not None
                and first.value.end_col_offset is not None
            ):
                spans.append(
                    (
                        first.value.lineno,
                        first.value.col_offset,
                        first.value.end_lineno,
                        first.value.end_col_offset,
                    )
                )

    if not spans:
        return source

    raw_lines = _split_ast_lines(body_src)
    orig_bodies: list[str] = []
    eols: list[str] = []
    chars_per_line: list[list[str]] = []
    for ln in raw_lines:
        body, eol = _split_line_ending(ln)
        orig_bodies.append(body)
        eols.append(eol)
        chars_per_line.append(list(body))

    total_lines = len(raw_lines)
    for start_ln, start_col, end_ln, end_col in spans:
        s_idx = start_ln - 1
        e_idx = end_ln - 1
        if s_idx < 0 or e_idx >= total_lines or s_idx > e_idx:
            continue
        if s_idx == e_idx:
            c_start = _utf8_col_to_char_idx(orig_bodies[s_idx], start_col)
            c_end = _utf8_col_to_char_idx(orig_bodies[s_idx], end_col)
            for c in range(c_start, min(c_end, len(chars_per_line[s_idx]))):
                chars_per_line[s_idx][c] = " "
        else:
            c_start = _utf8_col_to_char_idx(orig_bodies[s_idx], start_col)
            for c in range(c_start, len(chars_per_line[s_idx])):
                chars_per_line[s_idx][c] = " "
            for mid_idx in range(s_idx + 1, e_idx):
                for c in range(len(chars_per_line[mid_idx])):
                    chars_per_line[mid_idx][c] = " "
            c_end = _utf8_col_to_char_idx(orig_bodies[e_idx], end_col)
            for c in range(0, min(c_end, len(chars_per_line[e_idx]))):
                chars_per_line[e_idx][c] = " "

    rendered = "".join("".join(chars) + eol for chars, eol in zip(chars_per_line, eols))
    return ("\ufeff" + rendered) if has_bom else rendered


def _preprocess_hash_lang(source: str, *, strip_comments: bool, strip_strings: bool) -> str:
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        # Triple-quoted string (Python)
        if source[i : i + 3] in ('"""', "'''"):
            delim = source[i : i + 3]
            start = i
            i += 3
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if source[i : i + 3] == delim:
                    i += 3
                    break
                i += 1
            seg = source[start:i]
            out.append(_blank_preserving_newlines(seg) if strip_strings else seg)
            continue
        if ch in ('"', "'"):
            quote = ch
            start = i
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if source[i] == quote:
                    i += 1
                    break
                if source[i] == "\n":
                    break
                i += 1
            seg = source[start:i]
            out.append(_blank_preserving_newlines(seg) if strip_strings else seg)
            continue
        if ch == "#" and strip_comments:
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


_JS_LIKE_EXTS: frozenset[str] = frozenset(
    {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"}
)
_REGEX_PREV_KEYWORDS: frozenset[str] = frozenset(
    {"return", "case", "throw", "in", "of", "typeof", "void", "delete", "await", "yield", "else", "do", "new"}
)
_MARKUP_TOKEN_RE = re.compile(
    r"(<!--[\s\S]*?-->)|(<(script|style)\b[^>]*>)([\s\S]*?)(</\3>)",
    re.IGNORECASE,
)


def _can_start_js_regex(prev_token: str) -> bool:
    if not prev_token:
        return True
    if prev_token in _REGEX_PREV_KEYWORDS:
        return True
    return prev_token[-1] in "([,{;:!&|?=+-*~%^<>}"


def _scan_c_style_segment(
    source: str,
    start: int,
    *,
    strip_comments: bool,
    strip_strings: bool,
    ext: str,
    stop_on_rbrace: bool = False,
) -> tuple[str, int]:
    out: list[str] = []
    i = start
    n = len(source)
    is_go = ext == ".go"
    is_js = ext in _JS_LIKE_EXTS
    brace_depth = 0
    last_token = ""

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if stop_on_rbrace:
            if ch == "{":
                brace_depth += 1
            elif ch == "}":
                if brace_depth == 0:
                    return "".join(out), i
                brace_depth -= 1

        if source[i : i + 3] == '"""':
            seg_start = i
            i += 3
            while i < n:
                if source[i : i + 3] == '"""':
                    while i < n and source[i] == '"':
                        i += 1
                    break
                i += 1
            seg = source[seg_start:i]
            out.append(_blank_preserving_newlines(seg) if strip_strings else seg)
            last_token = '"'
            continue

        if ch == "`":
            if is_go:
                seg_start = i
                i += 1
                while i < n:
                    if source[i] == "`":
                        i += 1
                        break
                    i += 1
                seg = source[seg_start:i]
                out.append(_blank_preserving_newlines(seg) if strip_strings else seg)
                last_token = "`"
                continue
            # JS/TS template literal supporting `${expr}` and nested backticks
            out.append(" " if strip_strings else "`")
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    esc = source[i : i + 2]
                    out.append(_blank_preserving_newlines(esc) if strip_strings else esc)
                    i += 2
                    continue
                if source[i] == "`":
                    out.append(" " if strip_strings else "`")
                    i += 1
                    break
                if source[i : i + 2] == "${":
                    out.append("${")
                    i += 2
                    expr_str, i = _scan_c_style_segment(
                        source,
                        i,
                        strip_comments=strip_comments,
                        strip_strings=strip_strings,
                        ext=ext,
                        stop_on_rbrace=True,
                    )
                    out.append(expr_str)
                    if i < n and source[i] == "}":
                        out.append("}")
                        i += 1
                    continue
                c2 = source[i]
                out.append(("\n" if c2 == "\n" else " ") if strip_strings else c2)
                i += 1
            last_token = "`"
            continue

        if ch in ('"', "'"):
            quote = ch
            seg_start = i
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if source[i] == quote:
                    i += 1
                    break
                if source[i] == "\n":
                    break
                i += 1
            seg = source[seg_start:i]
            out.append(_blank_preserving_newlines(seg) if strip_strings else seg)
            last_token = quote
            continue

        if strip_comments and ch == "/" and nxt == "/":
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if strip_comments and ch == "/" and nxt == "*":
            seg_start = i
            i += 2
            while i < n:
                if source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    i += 2
                    break
                i += 1
            out.append(_blank_preserving_newlines(source[seg_start:i]))
            continue

        if is_js and ch == "/" and nxt not in ("/", "*") and _can_start_js_regex(last_token):
            j = i + 1
            in_class = False
            closed = False
            while j < n and source[j] != "\n":
                rc = source[j]
                if rc == "\\" and j + 1 < n and source[j + 1] != "\n":
                    j += 2
                    continue
                if rc == "[":
                    in_class = True
                elif rc == "]":
                    in_class = False
                elif rc == "/" and not in_class:
                    j += 1
                    while j < n and source[j].isalpha():
                        j += 1
                    closed = True
                    break
                j += 1
            if closed:
                out.append(source[i:j])
                i = j
                last_token = ")"
                continue

        if ch.isalpha() or ch == "_" or ch == "$":
            tok_start = i
            while i < n and (source[i].isalnum() or source[i] in "_$"):
                i += 1
            tok = source[tok_start:i]
            out.append(tok)
            last_token = tok
            continue

        out.append(ch)
        if not ch.isspace():
            last_token = ch
        i += 1

    return "".join(out), i


def _preprocess_c_style(
    source: str,
    *,
    strip_comments: bool,
    strip_strings: bool,
    ext: str = "",
) -> str:
    rendered, _ = _scan_c_style_segment(
        source,
        0,
        strip_comments=strip_comments,
        strip_strings=strip_strings,
        ext=ext,
    )
    return rendered


def preprocess_source_for_pattern(
    source: str,
    rel_path: str,
    *,
    strip_comments: bool,
    strip_strings: bool,
) -> str:
    """Language-aware, line-preserving comment/string stripper keeping comments & strings decoupled."""
    if not strip_comments and not strip_strings:
        return source
    ext = Path(rel_path).suffix.lower()
    if ext in _HASH_COMMENT_EXTS:
        src = _strip_python_docstrings(source) if (ext == ".py" and strip_comments) else source
        return _preprocess_hash_lang(src, strip_comments=strip_comments, strip_strings=strip_strings)
    if ext in _C_STYLE_COMMENT_EXTS:
        return _preprocess_c_style(
            source, strip_comments=strip_comments, strip_strings=strip_strings, ext=ext
        )
    if ext in _MARKUP_COMMENT_EXTS:
        if ext in (".html", ".htm", ".vue", ".svelte"):
            def _replace_markup(m: re.Match[str]) -> str:
                if m.group(1) is not None:
                    return _blank_preserving_newlines(m.group(1)) if strip_comments else m.group(1)
                tag_open, tag_name, body, tag_close = m.group(2), m.group(3).lower(), m.group(4), m.group(5)
                inner_ext = ".js" if tag_name == "script" else ".css"
                return (
                    tag_open
                    + _preprocess_c_style(
                        body, strip_comments=strip_comments, strip_strings=strip_strings, ext=inner_ext
                    )
                    + tag_close
                )

            return _MARKUP_TOKEN_RE.sub(_replace_markup, source)
        if strip_comments:
            return _HTML_COMMENT_RE.sub(lambda m: _blank_preserving_newlines(m.group(0)), source)
        return source
    if strip_strings:
        return _preprocess_c_style(source, strip_comments=False, strip_strings=True, ext=ext)
    return source


def _list_working_tree_pattern_files(repo_root: Path) -> list[str]:
    files: set[str] = set()
    single = repo_root / PATTERNS_SINGLE_REL_PATH
    if single.is_file():
        files.add(PATTERNS_SINGLE_REL_PATH)
    pdir = repo_root / PATTERNS_DIR_REL
    if pdir.is_dir():
        for rf in list(pdir.rglob("*.yaml")) + list(pdir.rglob("*.yml")):
            if rf.is_file():
                files.add(to_posix(rf.relative_to(repo_root)))
    return sorted(files)


def collect_pattern_rule_sources(
    repo_root: Path,
    policy: PolicyBundle,
    *,
    use_working_tree: bool = False,
) -> tuple[list[tuple[str, str]], str, int]:
    """Collect `.veriloop/rules/patterns.yaml` and `.veriloop/patterns/*.yaml` honoring SEC-1.

    Returns `(sources, rule_source_label, pending_working_tree_count)`.
    """
    if use_working_tree:
        sources: list[tuple[str, str]] = []
        for rel in _list_working_tree_pattern_files(repo_root):
            try:
                sources.append((rel, (repo_root / rel).read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
        return sources, "working_tree", 0

    read_from_base = policy.profile_cfg.review.read_policy_from_base
    use_strict_base = bool(
        read_from_base
        and policy.base_ref
        and ref_exists(repo_root, policy.base_ref)
        and policy.profile_source == "base"
    )

    if use_strict_base and policy.base_ref:
        base_map: dict[str, str] = {}
        single_content = read_file_at_ref(repo_root, policy.base_ref, PATTERNS_SINGLE_REL_PATH)
        if single_content is not None:
            base_map[PATTERNS_SINGLE_REL_PATH] = single_content
        for rel in list_files_at_ref(repo_root, policy.base_ref, PATTERNS_DIR_REL):
            if not (rel.endswith(".yaml") or rel.endswith(".yml")) or rel in base_map:
                continue
            content = read_file_at_ref(repo_root, policy.base_ref, rel)
            if content is not None:
                base_map[rel] = content

        pending_count = 0
        for rel in _list_working_tree_pattern_files(repo_root):
            try:
                local_text = (repo_root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if rel not in base_map or base_map[rel] != local_text:
                pending_count += 1

        ordered = [(rel, base_map[rel]) for rel in sorted(base_map)]
        return ordered, "base", pending_count

    sources = []
    for rel in _list_working_tree_pattern_files(repo_root):
        try:
            sources.append((rel, (repo_root / rel).read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return sources, "working_tree", 0


def _compile_rule(rule: PatternRule, warnings: list[str]) -> bool:
    flags = 0
    if rule.multiline:
        flags |= re.MULTILINE
    if rule.dotall:
        flags |= re.DOTALL
    if rule.case_insensitive:
        flags |= re.IGNORECASE
    try:
        rule.compiled = re.compile(rule.pattern, flags)
        return True
    except re.error as exc:
        warnings.append(
            f"{rule.source_file}: rule '{rule.rule_id}' has invalid regex {rule.pattern!r} ({exc}); skipped."
        )
        return False


def parse_pattern_sources(
    sources: list[tuple[str, str]],
    *,
    overridden_ids: list[str] | None = None,
) -> tuple[list[PatternRule], list[str], list[str]]:
    """Parse pattern YAML files into compiled PatternRule list + preset names + config warnings."""
    warnings: list[str] = []
    preset_specs: dict[str, tuple[str, dict[str, Any]]] = {}
    custom_rules_by_id: dict[str, PatternRule] = {}

    for rel, raw_text in sources:
        if not raw_text.strip():
            continue
        try:
            data = yaml.safe_load(raw_text)
        except yaml.YAMLError as exc:
            warnings.append(f"{rel}: YAML syntax error ({exc}); skipped.")
            continue
        if data is None:
            continue
        if not isinstance(data, dict):
            warnings.append(f"{rel}: expected YAML mapping at root; skipped.")
            continue

        for key in sorted(data):
            if key not in ("version", "presets", "rules"):
                warnings.append(f"{rel}: unknown top-level key '{key}' (ignored).")

        raw_presets = data.get("presets") or []
        if not isinstance(raw_presets, list):
            warnings.append(f"{rel}:presets: expected list; ignored.")
        else:
            for idx, entry in enumerate(raw_presets):
                if isinstance(entry, str):
                    pname = entry.strip()
                    if pname and pname not in preset_specs:
                        preset_specs[pname] = (rel, {})
                elif isinstance(entry, dict):
                    for k in sorted(entry):
                        if k not in _ALLOWED_PRESET_OBJ_KEYS:
                            warnings.append(f"{rel}:presets[{idx}]: unknown key '{k}' (ignored).")
                    pname = str(entry.get("name", "")).strip()
                    if not pname:
                        warnings.append(f"{rel}:presets[{idx}]: missing required 'name'; skipped.")
                        continue
                    prev_ov = preset_specs[pname][1] if pname in preset_specs else {}
                    merged_ov = dict(prev_ov)
                    for k in ("level", "scope", "paths", "exclude_paths", "allow_marker"):
                        if k not in entry:
                            continue
                        if entry[k] is None:
                            if k == "allow_marker":
                                merged_ov[k] = ""
                            continue
                        if k == "exclude_paths" and isinstance(merged_ov.get("exclude_paths"), list) and isinstance(entry[k], list):
                            merged_ov[k] = list(merged_ov["exclude_paths"]) + list(entry[k])
                        else:
                            merged_ov[k] = entry[k]
                    merged_ov["name"] = pname
                    preset_specs[pname] = (rel, merged_ov)
                else:
                    warnings.append(f"{rel}:presets[{idx}]: expected string or mapping; skipped.")

        raw_rules = data.get("rules") or []
        if not isinstance(raw_rules, list):
            warnings.append(f"{rel}:rules: expected list; ignored.")
            continue

        for idx, raw_rule in enumerate(raw_rules):
            if not isinstance(raw_rule, dict):
                warnings.append(f"{rel}:rules[{idx}]: expected mapping; skipped.")
                continue
            for k in sorted(raw_rule):
                if k not in _ALLOWED_RULE_KEYS:
                    warnings.append(f"{rel}:rules[{idx}]: unknown key '{k}' (ignored).")

            rid = str(raw_rule.get("id", "")).strip()
            match_path_only = bool(raw_rule.get("match_path_only", False))
            pat = raw_rule.get("pattern")
            if not rid:
                warnings.append(f"{rel}:rules[{idx}]: missing required 'id'; skipped.")
                continue
            if match_path_only and (pat is None or pat == ""):
                pat = r"\A"
            if not isinstance(pat, str) or not pat:
                warnings.append(f"{rel}:rules[{idx}] ({rid}): missing required string 'pattern'; skipped.")
                continue

            raw_level = str(raw_rule.get("level", "ERROR")).upper().strip()
            if raw_level not in ("ERROR", "WARNING"):
                warnings.append(f"{rel}:rules[{idx}] ({rid}): invalid level {raw_level!r}; using 'ERROR'.")
                raw_level = "ERROR"

            raw_scope = str(raw_rule.get("scope", "added_lines")).strip().lower()
            if raw_scope not in ("added_lines", "file"):
                warnings.append(
                    f"{rel}:rules[{idx}] ({rid}): invalid scope {raw_scope!r}; using 'added_lines'."
                )
                raw_scope = "added_lines"

            paths_val = raw_rule.get("paths") or []
            excl_val = raw_rule.get("exclude_paths") or []
            docs_val = raw_rule.get("related_docs") or []
            if not isinstance(paths_val, list):
                warnings.append(f"{rel}:rules[{idx}] ({rid}): 'paths' must be a list; ignored.")
                paths_val = []
            if not isinstance(excl_val, list):
                warnings.append(f"{rel}:rules[{idx}] ({rid}): 'exclude_paths' must be a list; ignored.")
                excl_val = []
            if not isinstance(docs_val, list):
                docs_val = []

            allow_marker_raw = raw_rule.get("allow_marker", "veriloop-allow")
            allow_marker = str(allow_marker_raw) if allow_marker_raw is not None else ""

            verify_exists_cfg: dict[str, Any] | None = None
            raw_ve = raw_rule.get("verify_exists")
            if raw_ve is not None:
                if isinstance(raw_ve, list):
                    ve_paths = [str(p) for p in raw_ve if str(p).strip()]
                    if ve_paths:
                        verify_exists_cfg = {
                            "paths": ve_paths,
                            "pattern": pat,
                            "case_insensitive": bool(raw_rule.get("case_insensitive", False)),
                        }
                    else:
                        warnings.append(
                            f"{rel}:rules[{idx}] ({rid}): 'verify_exists' path list is empty; ignored."
                        )
                elif isinstance(raw_ve, dict):
                    for vk in sorted(raw_ve):
                        if vk not in ("paths", "pattern", "case_insensitive"):
                            warnings.append(
                                f"{rel}:rules[{idx}] ({rid}).verify_exists: unknown key '{vk}' (ignored)."
                            )
                    raw_vp = raw_ve.get("paths")
                    if isinstance(raw_vp, str) and raw_vp.strip():
                        ve_paths = [raw_vp.strip()]
                    elif isinstance(raw_vp, list):
                        ve_paths = [str(p) for p in raw_vp if str(p).strip()]
                    else:
                        ve_paths = []
                    ve_pat = str(raw_ve.get("pattern") or pat)
                    if not ve_paths:
                        warnings.append(
                            f"{rel}:rules[{idx}] ({rid}).verify_exists: requires non-empty 'paths'; ignored."
                        )
                    else:
                        try:
                            re.compile(ve_pat)
                        except re.error as exc:
                            warnings.append(
                                f"{rel}:rules[{idx}] ({rid}).verify_exists: invalid regex {ve_pat!r} ({exc}); ignored."
                            )
                        else:
                            verify_exists_cfg = {
                                "paths": ve_paths,
                                "pattern": ve_pat,
                                "case_insensitive": bool(
                                    raw_ve.get("case_insensitive", raw_rule.get("case_insensitive", False))
                                ),
                            }
                else:
                    warnings.append(
                        f"{rel}:rules[{idx}] ({rid}): 'verify_exists' must be a list of globs or mapping; ignored."
                    )

            full_id = rid if (rid.startswith("pattern:") or rid.startswith("preset:")) else f"pattern:{rid}"
            rule = PatternRule(
                rule_id=full_id,
                pattern=pat,
                level=raw_level,
                scope=raw_scope,
                paths=[str(p) for p in paths_val],
                exclude_paths=[str(p) for p in excl_val],
                multiline=bool(raw_rule.get("multiline", False)),
                dotall=bool(raw_rule.get("dotall", False)),
                case_insensitive=bool(raw_rule.get("case_insensitive", False)),
                strip_comments=bool(raw_rule.get("strip_comments", True)),
                strip_strings=bool(raw_rule.get("strip_strings", False)),
                match_path_only=match_path_only,
                allow_marker=allow_marker,
                message=str(raw_rule.get("message") or f"Matched forbidden pattern `{rid}`.").strip(),
                remediation_hint=str(
                    raw_rule.get("remediation_hint")
                    or f"Refactor to satisfy rule `{rid}` (see {rel})."
                ).strip(),
                related_docs=[str(d) for d in docs_val] or [rel],
                verify_exists=verify_exists_cfg,
                source_file=rel,
            )
            if _compile_rule(rule, warnings):
                if full_id in custom_rules_by_id and overridden_ids is not None:
                    overridden_ids.append(full_id)
                custom_rules_by_id[full_id] = rule

    compiled_rules: list[PatternRule] = []
    active_presets: list[str] = []
    for pname, (src_rel, overrides) in preset_specs.items():
        lvl_ovr: str | None = None
        if "level" in overrides and overrides["level"] is not None:
            cand = str(overrides["level"]).upper().strip()
            if cand in ("ERROR", "WARNING"):
                lvl_ovr = cand
            else:
                warnings.append(f"{src_rel}:preset '{pname}': invalid level {cand!r}; using default.")
        scp_ovr: str | None = None
        if "scope" in overrides and overrides["scope"] is not None:
            cand_s = str(overrides["scope"]).strip().lower()
            if cand_s in ("added_lines", "file"):
                scp_ovr = cand_s
            else:
                warnings.append(f"{src_rel}:preset '{pname}': invalid scope {cand_s!r}; using default.")
        raw_paths_ovr = overrides.get("paths")
        paths_ovr: list[str] | None = None
        if raw_paths_ovr is not None:
            if isinstance(raw_paths_ovr, list):
                paths_ovr = [str(p) for p in raw_paths_ovr]
            else:
                warnings.append(f"{src_rel}:preset '{pname}': 'paths' must be a list; ignored.")
        raw_excl_ovr = overrides.get("exclude_paths")
        excl_ovr: list[str] | None = None
        if raw_excl_ovr is not None:
            if isinstance(raw_excl_ovr, list):
                excl_ovr = [str(p) for p in raw_excl_ovr]
            else:
                warnings.append(f"{src_rel}:preset '{pname}': 'exclude_paths' must be a list; ignored.")
        allow_marker_ovr: str | None = None
        if "allow_marker" in overrides:
            raw_am = overrides["allow_marker"]
            allow_marker_ovr = "" if raw_am is None else str(raw_am)

        built = _build_preset_rules(
            pname,
            level_override=lvl_ovr,
            scope_override=scp_ovr,
            paths_override=paths_ovr,
            extra_excludes=excl_ovr,
            allow_marker_override=allow_marker_ovr,
            source_file=src_rel,
        )
        if built is None:
            warnings.append(f"{src_rel}: unknown preset '{pname}' (ignored).")
            continue
        active_presets.append(pname)
        for pr in built:
            if _compile_rule(pr, warnings):
                compiled_rules.append(pr)

    compiled_rules.extend(custom_rules_by_id.values())
    return compiled_rules, active_presets, warnings


def _read_text_file_safe(full_path: Path) -> str | None:
    try:
        if not full_path.is_file():
            return None
        if full_path.stat().st_size > MAX_PATTERN_FILE_BYTES:
            return None
        raw = full_path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _rule_matches_path(rule: PatternRule, rel_path: str) -> bool:
    if rule.paths and not match_any_glob(rel_path, rule.paths):
        return False
    if rule.extra_include_paths and not match_any_glob(rel_path, rule.extra_include_paths):
        return False
    if rule.exclude_paths and match_any_glob(rel_path, rule.exclude_paths):
        return False
    return True


def _is_standalone_comment_line(line: str) -> bool:
    """Return True if `line` is a standalone comment line without code on the same line."""
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith(("#", "//", "--")):
        return True
    if stripped.startswith("/*"):
        close_idx = stripped.find("*/", 2)
        return close_idx == -1 or close_idx == len(stripped) - 2
    if stripped in ("*/", "*"):
        return True
    if stripped.startswith(("* ", "*\t")):
        close_idx = stripped.find("*/", 1)
        if close_idx != -1:
            return close_idx == len(stripped) - 2
        return not re.search(r"\s(?:#|//)", stripped)
    if stripped.startswith("<!--"):
        close_idx = stripped.find("-->", 4)
        return close_idx == -1 or close_idx == len(stripped) - 3
    return False


def _has_allow_marker(raw_lines: list[str], start_line: int, end_line: int, marker: str) -> bool:
    if not marker:
        return False
    lo = max(1, start_line)
    hi = min(len(raw_lines), end_line)
    for ln in range(lo, hi + 1):
        if marker in raw_lines[ln - 1]:
            return True
    prev_ln = start_line - 1
    if 1 <= prev_ln <= len(raw_lines):
        prev_text = raw_lines[prev_ln - 1]
        if marker in prev_text and _is_standalone_comment_line(prev_text):
            return True
    return False


def evaluate_pattern_rules(
    repo_root: Path,
    policy: PolicyBundle | None,
    rules: list[PatternRule],
    changes: list[DiffFile],
    *,
    mode: str = "fast",
    all_files: list[str] | None = None,
    explicit_paths: list[str] | None = None,
    gate_name: str = "gate-5-rules",
) -> list[Finding]:
    """Execute compiled pattern rules against target repository files."""
    if not rules:
        return []

    changes_by_path: dict[str, DiffFile] = {
        to_posix(c.path): c for c in changes if not c.is_deleted
    }
    if explicit_paths is not None:
        file_scope_targets = sorted({to_posix(p) for p in explicit_paths})
        added_scope_targets = file_scope_targets
    elif mode == "full":
        repo_files = (
            all_files if all_files is not None else list_tracked_and_untracked_files(repo_root)
        )
        file_scope_targets = sorted({to_posix(f) for f in repo_files})
        added_scope_targets = sorted(changes_by_path)
    else:
        file_scope_targets = sorted(changes_by_path)
        added_scope_targets = file_scope_targets

    # Cache raw text and preprocessed variants per (path, strip_comments, strip_strings)
    raw_cache: dict[str, str | None] = {}
    raw_lines_cache: dict[str, list[str]] = {}
    proc_cache: dict[tuple[str, bool, bool], str] = {}

    def _get_raw(rel: str) -> str | None:
        if rel not in raw_cache:
            raw_cache[rel] = _read_text_file_safe(repo_root / rel)
        return raw_cache[rel]

    def _get_raw_lines(rel: str, raw_text: str) -> list[str]:
        if rel not in raw_lines_cache:
            raw_lines_cache[rel] = raw_text.splitlines()
        return raw_lines_cache[rel]

    def _get_processed(rel: str, raw_text: str, strip_c: bool, strip_s: bool) -> str:
        key = (rel, strip_c, strip_s)
        if key not in proc_cache:
            proc_cache[key] = preprocess_source_for_pattern(
                raw_text, rel, strip_comments=strip_c, strip_strings=strip_s
            )
        return proc_cache[key]

    findings: list[Finding] = []
    for rule in rules:
        compiled = rule.compiled
        is_path_only = rule.match_path_only or rule.pattern == r"\A"
        if compiled is None and not is_path_only:
            continue
        use_added_filter = rule.scope == "added_lines" and explicit_paths is None
        targets = added_scope_targets if use_added_filter else file_scope_targets

        for rel in targets:
            if not _rule_matches_path(rule, rel):
                continue
            if is_path_only:
                if use_added_filter and rel not in changes_by_path:
                    continue
                if not (repo_root / rel).is_file():
                    continue
                if not rule.match_path_only and rule.allow_marker:
                    probe_text = _get_raw(rel)
                    if probe_text is not None and _has_allow_marker(
                        _get_raw_lines(rel, probe_text), 1, 1, rule.allow_marker
                    ):
                        continue
                owners = policy.resolve_owners(rel) if policy is not None else []
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id=rule.rule_id,
                        level=rule.level,
                        file=rel,
                        line=1,
                        message=rule.message,
                        remediation_hint=rule.remediation_hint,
                        related_docs=list(rule.related_docs),
                        escalate_to_signoff=(rule.level == "WARNING"),
                        owners=owners,
                    )
                )
                continue

            if compiled is None:
                continue

            added_set: set[int] | None = None
            if use_added_filter:
                df = changes_by_path.get(rel)
                if not df or not df.added_lines:
                    continue
                added_set = {ln for ln, _ in df.added_lines}

            raw_text = _get_raw(rel)
            if raw_text is None:
                continue
            raw_lines = _get_raw_lines(rel, raw_text)
            processed = _get_processed(rel, raw_text, rule.strip_comments, rule.strip_strings)
            owners = policy.resolve_owners(rel) if policy is not None else []

            if rule.multiline or rule.dotall:
                reported_lines: set[int] = set()
                for m in compiled.finditer(processed):
                    start_ln = processed.count("\n", 0, m.start()) + 1
                    end_pos = max(m.start(), m.end() - 1)
                    end_ln = processed.count("\n", 0, end_pos) + 1
                    if added_set is not None and not any(
                        start_ln <= ln <= end_ln for ln in added_set
                    ):
                        continue
                    if _has_allow_marker(raw_lines, start_ln, end_ln, rule.allow_marker):
                        continue
                    if start_ln in reported_lines:
                        continue
                    reported_lines.add(start_ln)
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id=rule.rule_id,
                            level=rule.level,
                            file=rel,
                            line=start_ln,
                            message=rule.message,
                            remediation_hint=rule.remediation_hint,
                            related_docs=list(rule.related_docs),
                            escalate_to_signoff=(rule.level == "WARNING"),
                            owners=owners,
                        )
                    )
            else:
                proc_lines = processed.splitlines()
                line_indices = (
                    sorted(ln for ln in added_set if 1 <= ln <= len(proc_lines))
                    if added_set is not None
                    else range(1, len(proc_lines) + 1)
                )
                for ln in line_indices:
                    if not compiled.search(proc_lines[ln - 1]):
                        continue
                    if _has_allow_marker(raw_lines, ln, ln, rule.allow_marker):
                        continue
                    findings.append(
                        Finding(
                            gate=gate_name,
                            rule_id=rule.rule_id,
                            level=rule.level,
                            file=rel,
                            line=ln,
                            message=rule.message,
                            remediation_hint=rule.remediation_hint,
                            related_docs=list(rule.related_docs),
                            escalate_to_signoff=(rule.level == "WARNING"),
                            owners=owners,
                        )
                    )

    return findings


def run_pattern_engine(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    mode: str = "fast",
    all_files: list[str] | None = None,
    use_working_tree: bool = False,
    explicit_paths: list[str] | None = None,
) -> tuple[list[Finding], dict[str, Any], list[str]]:
    """Collect, parse, and evaluate native pattern rules; return `(findings, metadata, warnings)`."""
    sources, rule_source, pending_count = collect_pattern_rule_sources(
        repo_root, policy, use_working_tree=use_working_tree
    )
    overridden_ids: list[str] = []
    rules, active_presets, warnings = parse_pattern_sources(sources, overridden_ids=overridden_ids)
    findings = evaluate_pattern_rules(
        repo_root,
        policy,
        rules,
        changes,
        mode=mode,
        all_files=all_files,
        explicit_paths=explicit_paths,
    )
    scope_relaxed_rule_ids: list[str] = (
        sorted({r.rule_id for r in rules if r.scope == "added_lines"})
        if (use_working_tree and explicit_paths is not None and not changes)
        else []
    )
    meta: dict[str, Any] = {
        "pattern_rule_files": [rel for rel, _ in sources],
        "pattern_rule_count": len(rules),
        "pattern_presets": active_presets,
        "pattern_rule_source": rule_source,
        "pending_working_tree_rule_files": pending_count,
        "overridden_rule_ids": overridden_ids,
        "scope_relaxed_rule_ids": scope_relaxed_rule_ids,
    }
    return findings, meta, warnings
