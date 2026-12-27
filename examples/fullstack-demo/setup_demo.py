"""Generate an isolated fullstack-demo Git repository with 6 planted scenarios.

Usage:
    python examples/fullstack-demo/setup_demo.py [--target DIR] [--uncommitted]
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

DEMO_ROOT = Path(__file__).resolve().parent


def _rmtree_force(path: Path) -> None:
    """Remove a directory tree on Windows/macOS/Linux, handling read-only .git objects."""
    def _on_error(func: object, p: str, _exc_info: object) -> None:
        os.chmod(p, stat.S_IWRITE)
        if callable(func):
            func(p)

    shutil.rmtree(path, onerror=_on_error)


def _run_git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def build_demo_repo(target: Path, *, uncommitted: bool = False) -> Path:
    """Create a fresh Git repository containing `main` and `feat/badge-upgrade`."""
    if target.exists():
        _rmtree_force(target)
    target.mkdir(parents=True, exist_ok=True)

    shutil.copytree(DEMO_ROOT / "base", target, dirs_exist_ok=True)
    shutil.copy2(DEMO_ROOT / "spec.md", target / "spec.md")

    _run_git(target, "init", "-b", "main")
    _run_git(target, "config", "user.name", "Veriloop Demo")
    _run_git(target, "config", "user.email", "demo@veriloop.dev")
    _run_git(target, "add", "-A")
    _run_git(target, "commit", "-m", "chore: initial baseline")

    _run_git(target, "checkout", "-b", "feat/badge-upgrade")
    shutil.copytree(DEMO_ROOT / "feature", target, dirs_exist_ok=True)

    if not uncommitted:
        _run_git(target, "add", "-A")
        _run_git(target, "commit", "-m", "feat: upgrade badge length")

    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Create an isolated veriloop demo Git repo.")
    parser.add_argument(
        "--target",
        type=Path,
        default=None,
        help="Destination directory (defaults to a fresh temporary directory).",
    )
    parser.add_argument(
        "--uncommitted",
        action="store_true",
        help="Leave feature branch changes uncommitted in the working tree.",
    )
    args = parser.parse_args()

    target = args.target.resolve() if args.target else Path(tempfile.mkdtemp(prefix="veriloop-demo-"))
    repo = build_demo_repo(target, uncommitted=args.uncommitted)
    print(f"Created veriloop fullstack-demo repo at: {repo}")
    print("Next steps:")
    print(f'  cd "{repo}"')
    print("  veriloop check --fast --base main")
    print("  veriloop bundle --base main --spec spec.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
