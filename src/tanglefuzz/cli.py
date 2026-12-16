"""Command-line entry point. Subcommands (run, replay, shrink, export-elle) arrive with
the controller in milestone 1."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from tanglefuzz._version import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tanglefuzz",
        description="Find concurrency bugs in multi-agent AI frameworks.",
    )
    parser.add_argument("--version", action="version", version=f"tanglefuzz {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    parser.parse_args(argv)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
