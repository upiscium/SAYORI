"""Command line:
`python3 -m sayori_runner
digest|watchdog|work|urgent|ask-watch|worker-watch|session-watch|tasks|notify`.
"""

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import TextIO

from . import (
    ask_work,
    backup_watch,
    cards,
    commands,
    decisions,
    github,
    gmail_muse,
    gmail_triage,
    muse,
    muse_work,
    session_watch,
    slack,
    task_desk,
    urgent,
    work,
    worker_watch,
)
from .collect import Collector, Collectors
from .config import Config, ConfigError, load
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
    sub.add_parser("work", help="answer returned drafts and put GO-given items out (every minute)")
    sub.add_parser("urgent", help="tell at once about mail that should not wait for the digest")
    sub.add_parser("ask-watch", help="tell about requests that still have no result")
    sub.add_parser("worker-watch", help="tell what the workers wait for and how they ended")
    sub.add_parser("session-watch", help="tell which Claude Code sessions wait for an answer")
    p = sub.add_parser("tasks", help="one operation on the owner's tasks (JSON in, JSON out)")
    p.add_argument("op", choices=task_desk.OPS)
    p = sub.add_parser("notify", help="send the notification for one item (manual check)")
    p.add_argument("--item", required=True, type=int, metavar="ID")
    return parser


def default_collectors(config: Config, env: Mapping[str, str]) -> Collectors:
    """What `digest` collects from: GitHub with `gh` (no model), Gmail through the Claude CLI,
    and Slack through 澪 when the way to her is set.

    With `SAYORI_GMAIL_VIA_MUSE_DIGEST=true`, Gmail is read by 澪 too: the Gmail and the Slack
    job are put first and waited for together (docs/gmail-muse/DESIGN.md)."""
    collectors: dict[str, Collector] = {
        "github": github.collector(config.github_owner),
        "github-oracle": github.oracle_collector(config.github_owner),
        "gmail": gmail_triage.collector(env),
    }
    way = muse.from_env(env)
    if gmail_muse.enabled(env):
        group = None
        if way is not None and way.connector:
            group = muse.JobGroup(InboxClient(config), way)
        collectors["gmail"] = gmail_muse.collector(group, env)
        if group is not None:
            collectors["slack"] = slack.grouped_collector(group, env)
            collectors["muse"] = muse_work.collector(InboxClient(config))
            return collectors
    if way is not None:
        collectors["slack"] = slack.collector(way, env, inbox=InboxClient(config))
        if way.connector:
            collectors["muse"] = muse_work.collector(InboxClient(config))
    return collectors


def _tasks(op: str, env: Mapping[str, str], now: datetime, given: TextIO, out: TextIO) -> int:
    """`tasks`: needs only the Vault's settings, not the inbox."""
    try:
        args = json.loads(given.read() or "{}")
    except ValueError:
        args = None
    if not isinstance(args, dict):
        return EXIT_USAGE
    answer = task_desk.call(op, args, env, now)
    print(json.dumps(answer, ensure_ascii=False), file=out)
    return EXIT_OK if answer["ok"] else EXIT_FAILED


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    now: Callable[[], datetime] = utc_now,
    collectors: Collectors | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run one command and return the exit code. `env`, `now`, `collectors` (what `digest`
    collects from, by source) and the streams can be replaced (tests)."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    args = _parser().parse_args(argv)
    env = os.environ if env is None else env
    if args.command == "tasks":
        return _tasks(args.op, env, now(), sys.stdin if stdin is None else stdin, out)
    try:
        config = load(env, digest=args.command == "digest")
    except ConfigError as exc:
        print("missing environment variables: " + ", ".join(exc.missing), file=err)
        return EXIT_USAGE
    ctx = commands.Context(config, InboxClient(config), NtfyClient(config), out, err)
    if args.command == "digest":
        started = now()
        if collectors is None:
            collectors = default_collectors(config, env)
        # In the evening it would only repeat the morning, at twice the cost.
        decide = decisions.from_env(env, ctx.inbox) if args.slot == "morning" else None
        make_cards = cards.from_env(env, ctx.inbox, config.github_owner) if decide else None
        run = run_for(args.slot, started)
        return commands.digest(run, ctx, collectors, started, decide, make_cards)
    if args.command == "watchdog":
        code = commands.watchdog(run_for(args.slot, now()), ctx)
        return max(code, backup_watch.watch(ctx, env, now()))
    if args.command == "work":
        return work.work(ctx, env)
    if args.command == "urgent":
        return urgent.urgent(ctx, env, now())
    if args.command == "ask-watch":
        return ask_work.watch(ctx)
    if args.command == "worker-watch":
        return worker_watch.watch(ctx, now())
    if args.command == "session-watch":
        return session_watch.watch(ctx, now())
    return commands.notify(args.item, ctx)
