"""Command-line interface for veriloop."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from veriloop import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="veriloop",
        description="Engineering quality closed-loop for AI-agent driven development.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"veriloop {__version__}",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    parser.parse_args(argv)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
