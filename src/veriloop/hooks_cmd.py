"""Ultra-fast pure-stdlib Antigravity lifecycle hooks (`veriloop hook`, <100ms, fail-open).

IMPORTANT: Do NOT import PyYAML or heavy modules in this file so startup stays fast.
"""

from __future__ import annotations

from functools import lru_cache
import json
import os
import posixpath
import re
import sys
from pathlib import Path
from typing import Any

from veriloop.constants import (
    ARCH_REL_PATH,
    CONFIG_DIR,
    DEFAULT_HARD_DENY_PATHS,
    PROFILE_REL_PATH,
    REPORTS_DIR_REL,
)


def _norm_posix(path: str) -> str:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


_TIER_RE = re.compile(r'^\s*tier\s*:\s*["\']?([a-zA-Z0-9_-]+)["\']?', re.MULTILINE)
_YAML_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*\s*:(?:\s|$)")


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
    """Translate a POSIX glob (including `**/` and `{a,b}`) into a regex fragment (pure stdlib)."""
    i = 0
    n = len(pat)
    parts: list[str] = []
    while i < n:
        ch = pat[i]
        if ch == "*":
            if i + 1 < n and pat[i + 1] == "*":
                if i + 2 < n and pat[i + 2] == "/":
                    parts.append("(?:.*/)?")
                    i += 3
                else:
                    parts.append(".*")
                    i += 2
            else:
                parts.append("[^/]*")
                i += 1
        elif ch == "?":
            parts.append("[^/]")
            i += 1
        elif ch == "[":
            end = pat.find("]", i + 1)
            if end == -1:
                parts.append(re.escape(ch))
                i += 1
            else:
                inner = pat[i + 1 : end]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                if not inner or inner == "^" or "[" in inner or "/" in inner or "..." in inner:
                    parts.append(re.escape(ch))
                    i += 1
                else:
                    cand = f"[{inner}]"
                    try:
                        re.compile(cand)
                    except re.error:
                        parts.append(re.escape(ch))
                        i += 1
                    else:
                        parts.append(cand)
                        i = end + 1
        elif ch == "{":
            brace = _find_matching_brace(pat, i)
            if brace is None:
                parts.append(re.escape(ch))
                i += 1
            else:
                end_idx, alts = brace
                parts.append("(?:" + "|".join(_glob_to_regex_body(alt) for alt in alts) + ")")
                i = end_idx + 1
        else:
            parts.append(re.escape(ch))
            i += 1
    return "".join(parts)


@lru_cache(maxsize=256)
def _compile_glob(pattern: str, ignore_case: bool) -> re.Pattern[str]:
    pat = _norm_posix(pattern).rstrip("/")
    flags = re.IGNORECASE if ignore_case else 0
    return re.compile("^" + _glob_to_regex_body(pat) + "$", flags)


def _match_glob(path: str, pattern: str, *, ignore_case: bool | None = None) -> bool:
    case_fold = (os.name == "nt") if ignore_case is None else ignore_case
    norm_path = _norm_posix(path).rstrip("/")
    return bool(_compile_glob(pattern, case_fold).match(norm_path))


def _strip_yaml_comment(raw: str) -> str:
    """Strip an unquoted YAML `#` comment while preserving `#` inside single/double quotes."""
    quote: str | None = None
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if quote == "'" and ch == "'" and i + 1 < n and raw[i + 1] == "'":
                i += 2
                continue
            if ch == quote:
                quote = None
        else:
            if ch in ('"', "'"):
                quote = ch
            elif ch == "#" and (i == 0 or raw[i - 1].isspace()):
                return raw[:i].rstrip()
        i += 1
    return raw.rstrip()


def _unquote_yaml_scalar(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    return s


def _split_yaml_flow_top_level(inner: str) -> list[str]:
    """Split a YAML flow sequence/mapping body on top-level commas without PyYAML."""
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    brace_depth = 0
    bracket_depth = 0
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if quote is not None:
            buf.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 1
                buf.append(inner[i])
            elif quote == "'" and ch == "'" and i + 1 < n and inner[i + 1] == "'":
                i += 1
                buf.append(inner[i])
            elif ch == quote:
                quote = None
        else:
            if ch in ('"', "'"):
                quote = ch
                buf.append(ch)
            elif ch == "{":
                brace_depth += 1
                buf.append(ch)
            elif ch == "}":
                brace_depth = max(0, brace_depth - 1)
                buf.append(ch)
            elif ch == "[":
                bracket_depth += 1
                buf.append(ch)
            elif ch == "]":
                bracket_depth = max(0, bracket_depth - 1)
                buf.append(ch)
            elif ch == "," and brace_depth == 0 and bracket_depth == 0:
                seg = "".join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_flow_kv(entry: str) -> tuple[str, str] | None:
    """Split a top-level `key: value` flow mapping entry respecting quotes and nesting."""
    quote: str | None = None
    brace_depth = 0
    bracket_depth = 0
    i = 0
    n = len(entry)
    while i < n:
        ch = entry[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if quote == "'" and ch == "'" and i + 1 < n and entry[i + 1] == "'":
                i += 2
                continue
            if ch == quote:
                quote = None
        else:
            if ch in ('"', "'"):
                quote = ch
            elif ch == "{":
                brace_depth += 1
            elif ch == "}":
                brace_depth = max(0, brace_depth - 1)
            elif ch == "[":
                bracket_depth += 1
            elif ch == "]":
                bracket_depth = max(0, bracket_depth - 1)
            elif ch == ":" and brace_depth == 0 and bracket_depth == 0:
                if i + 1 == n or entry[i + 1].isspace() or entry[i + 1] in ("[", "{", '"', "'"):
                    key = _unquote_yaml_scalar(entry[:i])
                    val = entry[i + 1 :].strip()
                    return key, val
        i += 1
    return None


def _parse_inline_yaml_list(val: str) -> list[str]:
    """Parse a flow-style YAML list like `["a/**", 'b/*.{ts,tsx}']` without PyYAML."""
    s = val.strip()
    if not (s.startswith("[") and s.endswith("]")):
        return []
    inner = s[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    for part in _split_yaml_flow_top_level(inner):
        tok = _unquote_yaml_scalar(part)
        if tok:
            items.append(tok)
    return items


def _extract_patterns_from_flow_mapping(obj_str: str) -> tuple[bool, list[str]]:
    """Extract `paths`/`globs`/`glob`/`path` patterns from a flow mapping `{...}`.

    Returns `(is_mapping, extracted_patterns)`. If `{...}` contains no top-level `key: value`
    pairs (e.g. a bare brace glob `{a/**,b/**}`), returns `(False, [])`.
    """
    s = obj_str.strip()
    if not (s.startswith("{") and s.endswith("}")):
        return False, []
    inner = s[1:-1].strip()
    if not inner:
        return True, []
    entries = _split_yaml_flow_top_level(inner)
    parsed_kvs = [_split_flow_kv(ent) for ent in entries]
    if not any(kv is not None for kv in parsed_kvs):
        return False, []
    out: list[str] = []
    for kv in parsed_kvs:
        if kv is None:
            continue
        key, val = kv
        if key not in ("paths", "globs", "glob", "path"):
            continue
        if val.startswith("[") and val.endswith("]"):
            out.extend(_parse_inline_yaml_list(val))
        elif val:
            tok = _unquote_yaml_scalar(val)
            if tok:
                out.append(tok)
    return True, out


def _extract_append_only_flow_list(val: str) -> list[str]:
    """Parse flow-style `append_only_paths` supporting strings and `{paths: [...]}` objects."""
    s = val.strip()
    if not (s.startswith("[") and s.endswith("]")):
        return []
    inner = s[1:-1].strip()
    if not inner:
        return []
    out: list[str] = []
    for part in _split_yaml_flow_top_level(inner):
        if part.startswith("{") and part.endswith("}"):
            is_map, map_pats = _extract_patterns_from_flow_mapping(part)
            if is_map:
                out.extend(map_pats)
                continue
        tok = _unquote_yaml_scalar(part)
        if tok:
            out.append(tok)
    return out


def _extract_arch_protected_patterns(arch_text: str) -> tuple[list[str], list[str]]:
    """Pure-stdlib extractor for `protected_paths.{hard_deny_silent_edit,append_only_paths}`."""
    hard_deny: list[str] = []
    append_only: list[str] = []

    in_protected = False
    protected_indent = -1
    active_key: str | None = None
    active_key_indent = -1
    ao_item_indent: int | None = None
    in_ao_nested_list = False
    ao_nested_indent = -1

    for raw_line in arch_text.splitlines():
        cleaned = _strip_yaml_comment(raw_line)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.lstrip(" ")

        if in_protected and indent <= protected_indent:
            in_protected = False
            active_key = None
            ao_item_indent = None
            in_ao_nested_list = False

        if not in_protected:
            if stripped.startswith("protected_paths:"):
                rest = stripped[len("protected_paths:") :].strip()
                if not rest:
                    in_protected = True
                    protected_indent = indent
                    active_key = None
                    ao_item_indent = None
                    in_ao_nested_list = False
            continue

        if active_key is not None:
            is_seq_item = stripped.startswith("- ") or stripped == "-"
            if indent < active_key_indent or (indent == active_key_indent and not is_seq_item):
                active_key = None
                ao_item_indent = None
                in_ao_nested_list = False

        if active_key is None:
            for target_key in ("hard_deny_silent_edit", "append_only_paths"):
                prefix = f"{target_key}:"
                if stripped.startswith(prefix):
                    rest = stripped[len(prefix) :].strip()
                    if rest.startswith("[") and rest.endswith("]"):
                        if target_key == "hard_deny_silent_edit":
                            hard_deny.extend(_parse_inline_yaml_list(rest))
                        else:
                            append_only.extend(_extract_append_only_flow_list(rest))
                    elif not rest:
                        active_key = target_key
                        active_key_indent = indent
                        ao_item_indent = None
                        in_ao_nested_list = False
                    break
            continue

        dest = hard_deny if active_key == "hard_deny_silent_edit" else append_only

        if active_key == "append_only_paths" and in_ao_nested_list:
            if indent < ao_nested_indent or (indent == ao_nested_indent and not stripped.startswith("-")):
                in_ao_nested_list = False
            elif stripped.startswith("- "):
                val = _unquote_yaml_scalar(stripped[2:])
                if val:
                    dest.append(val)
                continue

        if stripped == "-" and active_key == "append_only_paths":
            if ao_item_indent is None:
                ao_item_indent = indent
            continue

        if stripped.startswith("- "):
            if active_key == "append_only_paths":
                if ao_item_indent is None:
                    ao_item_indent = indent
                elif indent > ao_item_indent:
                    # Nested list item under a non-path property (e.g. `owners:`, `exclude:`)
                    continue
            item_body = stripped[2:].strip()
            if active_key == "append_only_paths" and not item_body.startswith(('"', "'")):
                if item_body.startswith("{") and item_body.endswith("}"):
                    is_map, map_pats = _extract_patterns_from_flow_mapping(item_body)
                    if is_map:
                        dest.extend(map_pats)
                        in_ao_nested_list = False
                        continue
                matched_obj_key = False
                for subk in ("paths", "globs", "glob", "path"):
                    sub_prefix = f"{subk}:"
                    if item_body.startswith(sub_prefix):
                        matched_obj_key = True
                        sub_rest = item_body[len(sub_prefix) :].strip()
                        if sub_rest.startswith("[") and sub_rest.endswith("]"):
                            dest.extend(_parse_inline_yaml_list(sub_rest))
                            in_ao_nested_list = False
                        elif sub_rest:
                            val = _unquote_yaml_scalar(sub_rest)
                            if val:
                                dest.append(val)
                            in_ao_nested_list = False
                        else:
                            in_ao_nested_list = True
                            ao_nested_indent = indent + 2
                        break
                if matched_obj_key:
                    continue
                if _YAML_KEY_RE.match(item_body):
                    in_ao_nested_list = False
                    continue
            val = _unquote_yaml_scalar(item_body)
            if val:
                dest.append(val)
        elif active_key == "append_only_paths":
            for subk in ("paths", "globs", "glob", "path"):
                sub_prefix = f"{subk}:"
                if stripped.startswith(sub_prefix):
                    sub_rest = stripped[len(sub_prefix) :].strip()
                    if sub_rest.startswith("[") and sub_rest.endswith("]"):
                        dest.extend(_parse_inline_yaml_list(sub_rest))
                        in_ao_nested_list = False
                    elif sub_rest:
                        val = _unquote_yaml_scalar(sub_rest)
                        if val:
                            dest.append(val)
                        in_ao_nested_list = False
                    else:
                        in_ao_nested_list = True
                        ao_nested_indent = indent
                    break

    return hard_deny, append_only


def _load_project_protected_patterns(workspace_root: Path | None) -> tuple[list[str], list[str]]:
    if workspace_root is None:
        return [], []
    arch_file = workspace_root / ARCH_REL_PATH
    if not arch_file.is_file():
        return [], []
    try:
        text = arch_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], []
    return _extract_arch_protected_patterns(text)


def _resolve_target_path(
    raw_path: str, workspace_root: Path | None = None
) -> tuple[str, Path | None, bool]:
    """Return `(normalized_posix_path, resolved_fs_path, is_within_workspace)`."""
    norm = _norm_posix(raw_path)
    target_resolved: Path | None = None
    in_workspace = False

    if workspace_root is not None:
        try:
            ws_resolved = workspace_root.resolve()
            p = Path(raw_path)
            target_resolved = p.resolve() if p.is_absolute() else (ws_resolved / p).resolve()
            try:
                norm = _norm_posix(str(target_resolved.relative_to(ws_resolved)))
                in_workspace = True
            except ValueError:
                ws_posix = _norm_posix(str(ws_resolved)).rstrip("/")
                tgt_posix = _norm_posix(str(target_resolved))
                if os.name == "nt" and tgt_posix.lower().startswith(ws_posix.lower() + "/"):
                    norm = tgt_posix[len(ws_posix) + 1 :]
                    in_workspace = True
        except OSError:
            pass

    norm = posixpath.normpath(norm)
    while norm.startswith("./"):
        norm = norm[2:]
    return norm, target_resolved, in_workspace


def _matches_any_pattern(
    norm_path: str,
    patterns: tuple[str, ...] | list[str],
    *,
    in_workspace: bool,
) -> bool:
    for raw_pat in patterns:
        pat = _norm_posix(raw_pat).rstrip("/")
        if not pat:
            continue
        if _match_glob(norm_path, pat):
            return True
        if not in_workspace and _match_glob(norm_path, f"**/{pat}"):
            return True
    return False


def _is_protected_path(raw_path: str, workspace_root: Path | None = None) -> bool:
    norm, _, in_workspace = _resolve_target_path(raw_path, workspace_root)
    if _matches_any_pattern(norm, DEFAULT_HARD_DENY_PATHS, in_workspace=in_workspace):
        return True
    if in_workspace and workspace_root is not None:
        project_hard_deny, _ = _load_project_protected_patterns(workspace_root)
        if project_hard_deny and _matches_any_pattern(norm, project_hard_deny, in_workspace=True):
            return True
    return False


def _read_stdin_json() -> dict[str, Any]:
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return {}
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _resolve_workspace(payload: dict[str, Any]) -> Path | None:
    cwd_val = payload.get("cwd")
    if isinstance(cwd_val, str) and cwd_val.strip():
        p = Path(cwd_val)
        if p.is_dir():
            return p
    ws = payload.get("workspacePaths")
    if isinstance(ws, list):
        for item in ws:
            if isinstance(item, str) and item.strip():
                p = Path(item)
                if p.is_dir():
                    return p
    return None


def handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    """Emit concise <=5-line workspace summary using strict Antigravity protojson schema."""
    ws = _resolve_workspace(payload)
    if ws is None:
        return {}
    profile_file = ws / PROFILE_REL_PATH
    if not profile_file.is_file():
        return {}

    tier = "lite"
    try:
        m = _TIER_RE.search(profile_file.read_text(encoding="utf-8", errors="replace"))
        if m:
            tier = m.group(1).lower()
    except OSError:
        pass

    pitfalls_dir = ws / CONFIG_DIR / "pitfalls"
    pitfall_count = len(list(pitfalls_dir.glob("PIT-*.md"))) if pitfalls_dir.is_dir() else 0

    open_findings = 0
    state_file = ws / REPORTS_DIR_REL / "review-state.json"
    if state_file.is_file():
        try:
            state = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(state, dict) and isinstance(state.get("open_findings"), list):
                open_findings = len(state["open_findings"])
        except (OSError, ValueError):
            pass

    msg = (
        f"[veriloop] Active tier={tier} | pitfalls={pitfall_count} | open_findings={open_findings}\n"
        "Read root AGENTS.md before editing; run `veriloop check --fast` after changes.\n"
        "Protected policy files (.veriloop/profile.yaml, dismissed.md, architecture.yaml, _index.yaml, patterns/, semgrep/, workflows/) require human approval."
    )
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": msg,
                }
            }
        ]
    }


def _extract_candidate_paths(tool_args: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in ("Path", "path", "TargetFile", "file_path"):
        val = tool_args.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    edits = tool_args.get("edits")
    if isinstance(edits, list):
        for entry in edits:
            if isinstance(entry, dict):
                p = entry.get("path")
                if isinstance(p, str) and p.strip():
                    paths.append(p.strip())
    return paths


def handle_pre_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    """Prompt for human confirmation when a write/edit tool targets a SEC-1 or append-only path."""
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "allow"}

    candidates = _extract_candidate_paths(args)
    if not candidates:
        return {"decision": "allow"}

    ws = _resolve_workspace(payload)
    project_hard_deny, project_append_only = _load_project_protected_patterns(ws)

    for candidate in candidates:
        norm, target_resolved, in_workspace = _resolve_target_path(candidate, ws)
        if _matches_any_pattern(norm, DEFAULT_HARD_DENY_PATHS, in_workspace=in_workspace) or (
            in_workspace
            and project_hard_deny
            and _matches_any_pattern(norm, project_hard_deny, in_workspace=True)
        ):
            return {
                "decision": "ask",
                "reason": (
                    f"Veriloop SEC-1 guard: '{candidate}' is a protected guardrail/policy file. "
                    "Confirm that a human explicitly approved editing it."
                ),
            }
        if (
            in_workspace
            and project_append_only
            and _matches_any_pattern(norm, project_append_only, in_workspace=True)
            and target_resolved is not None
            and target_resolved.is_file()
        ):
            return {
                "decision": "ask",
                "reason": (
                    f"Veriloop SEC-1 guard: '{candidate}' matches configured append_only_paths "
                    "and already exists on disk. Create a new versioned file instead, or confirm "
                    "that a human explicitly approved modifying it."
                ),
            }
    return {"decision": "allow"}


def run_hook(hook_name: str) -> int:
    """Entry point invoked by `veriloop hook <session-start|pre-tool-use>` (fail-open)."""
    try:
        payload = _read_stdin_json()
        if hook_name == "session-start":
            out = handle_session_start(payload)
        elif hook_name == "pre-tool-use":
            out = handle_pre_tool_use(payload)
        else:
            out = {}
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    except Exception:
        # Fail-open contract: never block IDE execution on hook error
        sys.stdout.write("{}\n")
    return 0
