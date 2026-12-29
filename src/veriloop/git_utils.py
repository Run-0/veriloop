"""Cross-platform Git utilities, diff/hunk parser, and base-ref reader (SEC-1)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


class BaseRefNotFoundError(ValueError):
    """Raised when an explicitly requested Git base ref does not exist."""


@dataclass
class DiffFile:
    """Represents a changed file between a base ref and the working tree."""

    path: str
    status: str  # 'A', 'M', 'D', 'R', '?'
    old_path: str | None = None
    added_lines: list[tuple[int, str]] = field(default_factory=list)
    deleted_lines: list[tuple[int, str]] = field(default_factory=list)
    hunks: list[tuple[int, int]] = field(default_factory=list)  # (start_line, line_count) in new file
    raw_diff: str = ""

    @property
    def is_deleted(self) -> bool:
        return self.status == "D"

    @property
    def is_added(self) -> bool:
        return self.status in ("A", "?")

    def contains_new_line(self, line: int) -> bool:
        """Return True if `line` falls inside any added/modified hunk of the new file."""
        for start, count in self.hunks:
            if count <= 0:
                continue
            if start <= line < start + count:
                return True
        return False


def to_posix(path: str | Path) -> str:
    """Normalize a relative path string to clean POSIX forward-slash form."""
    raw = str(path).replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.rstrip("/")


def run_git(
    repo_root: Path,
    args: list[str],
    *,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Execute a git command with UTF-8 decoding and cross-platform safety."""
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def is_git_repo(path: Path) -> bool:
    res = run_git(path, ["rev-parse", "--is-inside-work-tree"])
    return res.returncode == 0 and res.stdout.strip() == "true"


def find_repo_root(start: Path | None = None) -> Path:
    cwd = (start or Path.cwd()).resolve()
    res = run_git(cwd, ["rev-parse", "--show-toplevel"])
    if res.returncode == 0 and res.stdout.strip():
        return Path(res.stdout.strip()).resolve()
    return cwd


def ref_exists(repo_root: Path, ref: str) -> bool:
    if not ref:
        return False
    res = run_git(repo_root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    return res.returncode == 0


def get_ref_sha(repo_root: Path, ref: str) -> str | None:
    res = run_git(repo_root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if res.returncode == 0:
        return res.stdout.strip() or None
    return None


def get_head_sha(repo_root: Path) -> str | None:
    return get_ref_sha(repo_root, "HEAD")


def get_merge_base(repo_root: Path, base_ref: str, head_ref: str = "HEAD") -> str | None:
    """Compute common ancestor SHA (`git merge-base`) for PR three-dot diff semantics."""
    if not base_ref or not ref_exists(repo_root, base_ref) or not ref_exists(repo_root, head_ref):
        return None
    res = run_git(repo_root, ["merge-base", base_ref, head_ref])
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip()
    return None


def resolve_base_ref(
    repo_root: Path,
    explicit_base: str | None = None,
    configured_base: str | None = None,
) -> str | None:
    """Resolve the best available Git base reference.

    Raises `BaseRefNotFoundError` when an explicitly supplied `--base` ref does not exist,
    preventing silent fallback to `HEAD` (0-file false green in shallow clones or typos).
    """
    if not is_git_repo(repo_root):
        return None
    if explicit_base:
        if ref_exists(repo_root, explicit_base):
            return explicit_base
        raise BaseRefNotFoundError(
            f"Base Git ref {explicit_base!r} does not exist in '{repo_root}'. "
            "Fetch the base branch first (e.g. `git fetch origin <branch>`, or set "
            "`fetch-depth: 0` on `actions/checkout` in GitHub Actions)."
        )

    head_sha = get_head_sha(repo_root)

    # Group candidates by branch family so a synced configured/default branch (e.g. `main`
    # synced with `origin/main` or `develop` synced with `origin/develop`) returns its own ref
    # instead of jumping to an unrelated stale branch or `HEAD~1`.
    candidate_families: list[list[str]] = []
    if configured_base and configured_base.strip():
        cfg = configured_base.strip()
        cfg_family = [cfg]
        if cfg.startswith("origin/"):
            local_name = cfg[len("origin/") :]
            if local_name:
                cfg_family.append(local_name)
        elif not cfg.startswith("refs/"):
            cfg_family.append(f"origin/{cfg}")
        candidate_families.append(cfg_family)
    candidate_families.append(["origin/main", "main"])
    candidate_families.append(["origin/master", "master"])

    seen: set[str] = set()
    for family in candidate_families:
        family_first_existing: str | None = None
        for cand in family:
            if cand in seen:
                continue
            seen.add(cand)
            cand_sha = get_ref_sha(repo_root, cand)
            if cand_sha is None:
                continue
            if family_first_existing is None:
                family_first_existing = cand
            if head_sha is None or cand_sha != head_sha:
                return cand
        if family_first_existing is not None:
            return family_first_existing

    if head_sha and ref_exists(repo_root, "HEAD~1"):
        return "HEAD~1"
    return "HEAD" if head_sha else None


def read_file_at_ref(repo_root: Path, ref: str, rel_path: str) -> str | None:
    """Read file contents strictly from a Git ref via `git show <ref>:<path>` (SEC-1)."""
    posix = to_posix(rel_path)
    res = run_git(repo_root, ["show", f"{ref}:{posix}"])
    if res.returncode == 0:
        return res.stdout
    return None


def list_files_at_ref(repo_root: Path, ref: str, subdir: str) -> list[str]:
    """List files under `subdir` strictly from a Git ref via `git ls-tree` (SEC-1)."""
    posix_dir = to_posix(subdir)
    if not ref or not posix_dir:
        return []
    res = run_git(repo_root, ["ls-tree", "-r", "--name-only", ref, "--", posix_dir])
    if res.returncode != 0:
        return []
    return sorted(to_posix(line.strip()) for line in res.stdout.splitlines() if line.strip())


def get_dirty_paths(repo_root: Path) -> set[str]:
    """Return paths with uncommitted (staged, unstaged, or untracked) working-tree edits."""
    if not is_git_repo(repo_root):
        return set()
    res = run_git(repo_root, ["status", "--porcelain", "-uall"])
    if res.returncode != 0:
        return set()
    dirty: set[str] = set()
    for line in res.stdout.splitlines():
        if len(line) < 4:
            continue
        path_part = line[3:].strip()
        if " -> " in path_part:
            _, path_part = path_part.split(" -> ", 1)
        # Strip surrounding quotes git adds for non-ASCII or spaced paths
        if path_part.startswith('"') and path_part.endswith('"'):
            path_part = path_part[1:-1]
        dirty.add(to_posix(path_part))
    return dirty


def get_commit_messages(repo_root: Path, base_ref: str | None) -> list[str]:
    """Return commit messages between `base_ref` and `HEAD` (committed changes only)."""
    if not is_git_repo(repo_root) or not get_head_sha(repo_root):
        return []
    if base_ref and ref_exists(repo_root, base_ref):
        rev_range = f"{base_ref}..HEAD"
    else:
        rev_range = "HEAD"
    res = run_git(repo_root, ["log", rev_range, "--format=%B%x1e"])
    if res.returncode != 0:
        return []
    return [msg.strip() for msg in res.stdout.split("\x1e") if msg.strip()]


def get_ci_pr_text_fields() -> list[str]:
    """Extract PR title and body texts when running inside GitHub Actions CI."""
    texts: list[str] = []
    for env_key in ("VERILOOP_PR_TITLE", "VERILOOP_PR_BODY"):
        val = os.environ.get(env_key, "").strip()
        if val:
            texts.append(val)

    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if event_path:
        path = Path(event_path)
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
                pr = payload.get("pull_request") or {}
                if isinstance(pr, dict):
                    for key in ("title", "body"):
                        val = pr.get(key)
                        if isinstance(val, str) and val.strip():
                            texts.append(val.strip())
            except (OSError, ValueError):
                pass
    return texts


def get_ci_pr_labels() -> set[str]:
    """Extract exact GitHub PR label names from CI env or GITHUB_EVENT_PATH."""
    labels: set[str] = set()
    env_labels = os.environ.get("VERILOOP_PR_LABELS", "").strip()
    if env_labels:
        for raw_lbl in re.split(r"[,\n]", env_labels):
            cleaned = raw_lbl.strip()
            if cleaned:
                labels.add(cleaned)

    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if event_path:
        path = Path(event_path)
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
                pr = payload.get("pull_request") or {}
                if isinstance(pr, dict):
                    raw_list = pr.get("labels") or []
                    if isinstance(raw_list, list):
                        for lbl in raw_list:
                            if isinstance(lbl, dict) and lbl.get("name"):
                                cleaned = str(lbl["name"]).strip()
                                if cleaned:
                                    labels.add(cleaned)
            except (OSError, ValueError):
                pass
    return labels


def get_ci_pr_metadata_texts() -> list[str]:
    """Extract PR title, body, and label names when running inside GitHub Actions CI."""
    texts = get_ci_pr_text_fields()
    labels = sorted(get_ci_pr_labels())
    if labels:
        texts.append(" ".join(labels))
    return texts


_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_unified_diff(diff_text: str) -> list[DiffFile]:
    """Parse standard `git diff -U3` output into structured DiffFile objects."""
    files: list[DiffFile] = []
    if not diff_text.strip():
        return files

    chunks = re.split(r"(?=^diff --git )", diff_text, flags=re.MULTILINE)
    for chunk in chunks:
        if not chunk.startswith("diff --git "):
            continue
        lines = chunk.splitlines()
        header_match = re.match(r'^diff --git (?:"?a/(.*?)"?) (?:"?b/(.*?)"?)$', lines[0])
        if not header_match:
            continue
        old_path = to_posix(header_match.group(1))
        new_path = to_posix(header_match.group(2))
        status = "M"
        for meta_line in lines[1:8]:
            if meta_line.startswith("new file mode"):
                status = "A"
            elif meta_line.startswith("deleted file mode"):
                status = "D"
            elif meta_line.startswith("rename from "):
                status = "R"
                old_path = to_posix(meta_line[len("rename from "):].strip().strip('"'))
            elif meta_line.startswith("rename to "):
                new_path = to_posix(meta_line[len("rename to "):].strip().strip('"'))

        diff_file = DiffFile(
            path=old_path if status == "D" else new_path,
            old_path=old_path if status == "R" else None,
            status=status,
            raw_diff=chunk,
        )

        old_lineno = 0
        new_lineno = 0
        in_hunk = False
        for line in lines[1:]:
            hunk_m = _HUNK_HEADER_RE.match(line)
            if hunk_m:
                in_hunk = True
                old_lineno = int(hunk_m.group(1))
                new_start = int(hunk_m.group(3))
                new_count = int(hunk_m.group(4)) if hunk_m.group(4) is not None else 1
                new_lineno = new_start
                diff_file.hunks.append((new_start, new_count))
                continue
            if not in_hunk:
                continue
            if line.startswith("+") and not line.startswith("+++"):
                diff_file.added_lines.append((new_lineno, line[1:]))
                new_lineno += 1
            elif line.startswith("-") and not line.startswith("---"):
                diff_file.deleted_lines.append((old_lineno, line[1:]))
                old_lineno += 1
            elif line.startswith("\\ No newline"):
                continue
            else:
                old_lineno += 1
                new_lineno += 1

        files.append(diff_file)
    return files


def _build_untracked_diff_file(repo_root: Path, rel_path: str) -> DiffFile:
    posix = to_posix(rel_path)
    full = repo_root / posix
    added: list[tuple[int, str]] = []
    raw_lines: list[str] = [f"diff --git a/{posix} b/{posix}", "new file mode 100644"]
    try:
        raw_bytes = full.read_bytes()
        # Skip binary files from line-by-line decoding
        if b"\x00" not in raw_bytes[:4096]:
            text = raw_bytes.decode("utf-8", errors="replace")
            content_lines = text.splitlines()
            for idx, line in enumerate(content_lines, start=1):
                added.append((idx, line))
            if content_lines:
                raw_lines.append(f"@@ -0,0 +1,{len(content_lines)} @@")
                raw_lines.extend(f"+{line}" for line in content_lines[:200])
    except OSError:
        pass
    hunks = [(1, len(added))] if added else []
    return DiffFile(
        path=posix,
        status="?",
        added_lines=added,
        hunks=hunks,
        raw_diff="\n".join(raw_lines) + "\n",
    )


def collect_changes(
    repo_root: Path,
    base_ref: str | None = None,
    *,
    incremental_from: str | None = None,
    include_untracked: bool = True,
) -> list[DiffFile]:
    """Collect all changes between `<compare_ref>` and the live working tree."""
    if not is_git_repo(repo_root):
        return []

    diff_text = ""
    if incremental_from and ref_exists(repo_root, incremental_from):
        res = run_git(repo_root, ["diff", "-U3", "--no-color", "--find-renames", incremental_from])
        if res.returncode == 0:
            diff_text = res.stdout
    elif base_ref and ref_exists(repo_root, base_ref):
        compare_target = get_merge_base(repo_root, base_ref, "HEAD") or base_ref
        res = run_git(repo_root, ["diff", "-U3", "--no-color", "--find-renames", compare_target])
        if res.returncode == 0:
            diff_text = res.stdout
    elif get_head_sha(repo_root):
        res = run_git(repo_root, ["diff", "-U3", "--no-color", "--find-renames", "HEAD"])
        if res.returncode == 0:
            diff_text = res.stdout
    else:
        # Unborn HEAD (no commits yet): diff staged files against empty tree
        res = run_git(repo_root, ["diff", "--cached", "-U3", "--no-color", "--find-renames"])
        if res.returncode == 0:
            diff_text = res.stdout

    files = [
        f for f in parse_unified_diff(diff_text)
        if not f.path.startswith(".veriloop/reports/")
    ]
    seen = {f.path for f in files}

    if include_untracked:
        untracked_res = run_git(repo_root, ["ls-files", "--others", "--exclude-standard"])
        if untracked_res.returncode == 0:
            for line in untracked_res.stdout.splitlines():
                posix = to_posix(line.strip())
                if not posix or posix in seen:
                    continue
                if posix.startswith(".veriloop/reports/"):
                    continue
                files.append(_build_untracked_diff_file(repo_root, posix))
                seen.add(posix)

    return files


def list_tracked_and_untracked_files(repo_root: Path) -> list[str]:
    """List non-ignored repository files (tracked + untracked)."""
    if is_git_repo(repo_root):
        res = run_git(repo_root, ["ls-files", "--cached", "--others", "--exclude-standard"])
        if res.returncode == 0:
            return sorted(
                {
                    to_posix(line.strip())
                    for line in res.stdout.splitlines()
                    if line.strip() and (repo_root / line.strip()).is_file()
                }
            )
    result: list[str] = []
    for path in repo_root.rglob("*"):
        if path.is_file() and ".git" not in path.parts and ".venv" not in path.parts:
            result.append(to_posix(path.relative_to(repo_root)))
    return sorted(result)


def list_top_level_dirs(repo_root: Path, files: Iterable[str] | None = None) -> set[str]:
    """Return top-level directory names present in the repository."""
    file_list = list(files) if files is not None else list_tracked_and_untracked_files(repo_root)
    top_dirs: set[str] = set()
    for rel in file_list:
        parts = to_posix(rel).split("/")
        if len(parts) > 1 and parts[0]:
            top_dirs.add(parts[0])
    return top_dirs
