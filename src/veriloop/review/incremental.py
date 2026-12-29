"""Review state management, LOOP-6 auto-fix circuit breaker, and incremental tracking."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from veriloop.config import REPORTS_DIR_REL
from veriloop.git_utils import to_posix

STATE_FILENAME = "review-state.json"


def _state_path(repo_root: Path) -> Path:
    return repo_root / REPORTS_DIR_REL / STATE_FILENAME


def _default_state(max_retries: int = 3) -> dict[str, Any]:
    return {
        "version": 1,
        "last_reviewed_sha": None,
        "working_tree_dirty": False,
        "auto_fix_retries": 0,
        "max_auto_fix_retries": max(1, int(max_retries)),
        "updated_at": None,
        "open_findings": [],
        "resolved_findings": [],
    }


def load_review_state(repo_root: Path, *, max_retries: int | None = None) -> dict[str, Any]:
    """Load `.veriloop/reports/review-state.json` or return clean default state."""
    effective_default = 3 if max_retries is None else max(1, int(max_retries))
    path = _state_path(repo_root)
    if not path.is_file():
        return _default_state(max_retries=effective_default)
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            base = _default_state(max_retries=effective_default)
            base.update(data)
            if max_retries is not None:
                base["max_auto_fix_retries"] = effective_default
            return base
    except (OSError, ValueError):
        pass
    return _default_state(max_retries=effective_default)


def save_review_state(repo_root: Path, state: dict[str, Any]) -> Path:
    path = _state_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


def reset_review_state(repo_root: Path, *, max_retries: int = 3) -> dict[str, Any]:
    state = _default_state(max_retries=max(1, int(max_retries)))
    save_review_state(repo_root, state)
    return state


def record_fix_attempt(repo_root: Path, *, max_retries: int | None = None) -> tuple[int, bool]:
    """Increment the LOOP-6 auto-fix retry counter.

    When `max_retries` is explicitly supplied (e.g. from `profile.yaml`), it always
    overrides any stale `max_auto_fix_retries` previously persisted in `review-state.json`.

    Returns `(attempts, circuit_breaker_tripped)`.
    """
    state = load_review_state(repo_root, max_retries=max_retries)
    if max_retries is not None:
        limit = max(1, int(max_retries))
    else:
        limit = max(1, int(state.get("max_auto_fix_retries", 3)))
    attempts = int(state.get("auto_fix_retries", 0)) + 1
    state["auto_fix_retries"] = attempts
    state["max_auto_fix_retries"] = limit
    save_review_state(repo_root, state)
    return attempts, attempts >= limit


def _finding_fingerprint(item: dict[str, Any]) -> str:
    file_p = to_posix(str(item.get("file", "")))
    cat = str(item.get("category", "")).lower().strip()
    title = " ".join(str(item.get("title", "")).lower().split())[:80]
    return f"{file_p}|{cat}|{title}"


def reconcile_open_findings(
    repo_root: Path,
    new_active_findings: list[dict[str, Any]],
    *,
    head_sha: str | None,
    max_retries: int = 3,
    working_tree_dirty: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Update review-state.json with active findings and mark disappeared ones resolved.

    When `working_tree_dirty` is True, `last_reviewed_sha` is NOT advanced to `head_sha`
    because the reviewed snapshot included uncommitted edits beyond `HEAD`.
    """
    limit = max(1, int(max_retries))
    state = load_review_state(repo_root, max_retries=limit)
    prev_open = [f for f in state.get("open_findings", []) if isinstance(f, dict)]

    new_fps = {_finding_fingerprint(f) for f in new_active_findings}
    newly_resolved: list[dict[str, Any]] = []
    for old in prev_open:
        if _finding_fingerprint(old) not in new_fps:
            resolved_copy = dict(old)
            resolved_copy["status"] = "resolved"
            resolved_copy["resolved_at_sha"] = None if working_tree_dirty else head_sha
            newly_resolved.append(resolved_copy)

    next_open: list[dict[str, Any]] = []
    for idx, item in enumerate(new_active_findings, start=1):
        next_open.append(
            {
                "id": str(item.get("id") or f"F-{idx:03d}"),
                "file": to_posix(str(item.get("file", ""))),
                "start_line": int(item.get("start_line", 1)),
                "end_line": int(item.get("end_line", item.get("start_line", 1))),
                "severity": str(item.get("severity", "P2")),
                "confidence": int(item.get("confidence", 0)),
                "category": str(item.get("category", "")),
                "title": str(item.get("title", "")),
                "status": "open",
            }
        )

    existing_resolved = [f for f in state.get("resolved_findings", []) if isinstance(f, dict)]
    if working_tree_dirty:
        state["working_tree_dirty"] = True
    else:
        state["last_reviewed_sha"] = head_sha
        state["working_tree_dirty"] = False
    state["max_auto_fix_retries"] = limit
    state["open_findings"] = next_open
    state["resolved_findings"] = (existing_resolved + newly_resolved)[-50:]
    if not next_open:
        state["auto_fix_retries"] = 0
    save_review_state(repo_root, state)
    return state, newly_resolved
