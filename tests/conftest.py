"""Shared pytest helpers for creating cross-platform temporary Git repositories."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Veriloop Test")
    git(repo, "config", "user.email", "test@veriloop.dev")
    return repo


def write_text(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return path


def rmtree_force(path: Path) -> None:
    def _on_error(func: object, p: str, _exc: object) -> None:
        os.chmod(p, stat.S_IWRITE)
        if callable(func):
            func(p)

    if path.exists():
        shutil.rmtree(path, onerror=_on_error)
