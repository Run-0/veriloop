"""Ultra-fast pure-stdlib Antigravity lifecycle hooks (`veriloop hook`, <100ms, fail-open).

IMPORTANT: Do NOT import PyYAML or heavy modules in this file so startup stays fast.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import sys
from pathlib import Path
from typing import Any

from veriloop.constants import (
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


def _derive_protected_matchers(patterns: tuple[str, ...]) -> tuple[str, ...]:
    matchers: list[str] = []
    for raw in patterns:
        pat = _norm_posix(raw)
        if pat.endswith("/**"):
            matchers.append(pat[:-2])  # keep trailing "/" for directory prefix match
        else:
            matchers.append(pat)
    return tuple(matchers)


_PROTECTED_SUFFIXES_OR_PREFIXES: tuple[str, ...] = _derive_protected_matchers(
    DEFAULT_HARD_DENY_PATHS
)

_TIER_RE = re.compile(r'^\s*tier\s*:\s*["\']?([a-zA-Z0-9_-]+)["\']?', re.MULTILINE)


def _is_protected_path(raw_path: str, workspace_root: Path | None = None) -> bool:
    norm = _norm_posix(raw_path)
    if workspace_root is not None:
        try:
            ws_resolved = workspace_root.resolve()
            p = Path(raw_path)
            target_resolved = p.resolve() if p.is_absolute() else (ws_resolved / p).resolve()
            rel = _norm_posix(str(target_resolved.relative_to(ws_resolved)))
            norm = rel
        except (OSError, ValueError):
            pass
    norm = posixpath.normpath(norm)
    while norm.startswith("./"):
        norm = norm[2:]
    cmp_norm = norm.lower() if os.name == "nt" else norm
    for pat in _PROTECTED_SUFFIXES_OR_PREFIXES:
        cmp_pat = pat.lower() if os.name == "nt" else pat
        if cmp_pat.endswith("/"):
            if cmp_norm.startswith(cmp_pat) or f"/{cmp_pat}" in cmp_norm:
                return True
        else:
            if cmp_norm == cmp_pat or cmp_norm.endswith(f"/{cmp_pat}"):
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
    """Prompt for human confirmation when a write/edit tool targets a SEC-1 protected path."""
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "allow"}

    ws = _resolve_workspace(payload)
    for candidate in _extract_candidate_paths(args):
        if _is_protected_path(candidate, ws):
            return {
                "decision": "ask",
                "reason": (
                    f"Veriloop SEC-1 guard: '{candidate}' is a protected guardrail/policy file. "
                    "Confirm that a human explicitly approved editing it."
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
