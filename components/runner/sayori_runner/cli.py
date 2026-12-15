"""Command line: `python3 -m sayori_runner digest|watchdog|notify`."""

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import TextIO

from . import commands
from .config import ConfigError, load
from .inbox import InboxClient
from .ntfy import NtfyClient
from .slot import SLOTS, run_for, utc_now

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2  # missing settings, or a command line argparse rejects


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sayori_runner", description="SAYORI runner")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("digest", "make this run's digest item and notify"),
        ("watchdog", "if this run's digest is missing, add a notice and notify"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("--slot", required=True, choices=SLOTS)
    p = sub.add_parser("notify", help="send the notification for one item (manual check)")
    p.add_argument("--item", required=True, type=int, metavar="ID")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    now: Callable[[], datetime] = utc_now,
    compose: commands.Compose = commands.placeholder_compose,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run one command and return the exit code. `env`, `now`, `compose` and the streams can
    be replaced (tests, and #4 for `compose`)."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    args = _parser().parse_args(argv)
    try:
        config = load(os.environ if env is None else env)
    except ConfigError as exc:
        print("missing environment variables: " + ", ".join(exc.missing), file=err)
        return EXIT_USAGE
    ctx = commands.Context(config, InboxClient(config), NtfyClient(config), out, err)
    if args.command == "digest":
        return commands.digest(run_for(args.slot, now()), ctx, compose)
    if args.command == "watchdog":
        return commands.watchdog(run_for(args.slot, now()), ctx)
    return commands.notify(args.item, ctx)
