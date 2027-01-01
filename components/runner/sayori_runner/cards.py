"""The morning digest as cards (docs/briefing/DESIGN.md, section 4.1).

The digest's text stays as it is. What the screen needs to show it as cards is kept beside it, as
`comment` records of `sayori-digest-cards: n/m <JSON>`. A screen that does not know them, or
cannot read them, shows the text.

No model is used here: the rules are fixed, and every count is counted, not read from a sentence.
Each matter and each task stands in one place only, the first of the sections it fits.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from . import decisions, github, vault_ask
from .collect import Entry, Result
from .decisions import Block, Matter, Text
from .inbox import InboxClient, InboxError
from .render import one_line, safe_url
from .slot import JST, Run
from .vault_dav import VaultError

PREFIX = "sayori-digest-cards: "
VERSION = 1
MAX_COMMENT = 4000  # what inbox-api takes
MAX_PARTS = 10
CAPS = (40, 20, 8, 3)  # rows of one section; fewer when it would take too many records
MAX_TITLE = 80
MAX_TEXT = 200

TODAY = 2  # cards under 今日やること
LATE = 7  # a task later than this is no longer of today: it is only counted
SOON = 3  # days before the date
LOOK_BACK = 7  # days looked back for the morning digest before this one
NAMES = {"gmail": "Gmail", "github": "GitHub", "slack": "Slack", "muse": "澪 からの知らせ"}
ORACLE = "自動の判断の記録"

Row = dict[str, Any]


@dataclass(frozen=True)
class Seen:
    """What is read for the cards alone. None: it could not be read (or, for the tasks, there is
    no Vault in the settings: then `vault` is False)."""

    tasks: vault_ask.Context | None = None
    vault: bool = True
    merged: Sequence[Entry] | None = None
    more_merged: bool = False
    working: Sequence[Mapping[str, Any]] | None = None
    worked: Sequence[Mapping[str, Any]] | None = None


Make = Callable[[Mapping[str, Result], Block, Run, Mapping[str, int]], list[str]]


def from_env(env: Mapping[str, str], inbox: InboxClient, owner: str, gh: str = "gh") -> Make:
    def make(
        results: Mapping[str, Result], block: Block, run: Run, drafts: Mapping[str, int]
    ) -> list[str]:
        since = before(inbox, run.day)
        seen = read(env, inbox, owner, since, run.day, gh)
        return lines(lambda cap: deal(results, block, seen, since, run.day, drafts, cap))

    return make


# --- reading


def before(inbox: InboxClient, today: date) -> date:
    """The day of the morning digest before this one: 昨日 goes from there. Yesterday when there
    is none within a week."""
    yesterday = today - timedelta(days=1)
    for back in range(1, LOOK_BACK + 1):
        day = today - timedelta(days=back)
        try:
            if inbox.get_by_key(Run(day, "morning").digest_key) is not None:
                return day
        except InboxError:
            break
    return yesterday


def read(
    env: Mapping[str, str], inbox: InboxClient, owner: str, since: date, today: date, gh: str = "gh"
) -> Seen:
    vault = vault_ask.connect(env)
    tasks = None
    if vault is not None:
        try:
            tasks = vault_ask.load(vault, vault_ask.cache_file(env))
        except VaultError:
            pass
    merged, more = None, False
    try:
        merged, more = github.merged(owner, since, today - timedelta(days=1), gh)
    except github.GhError:
        pass
    working = worked = None
    try:
        working = inbox.worker_items("tasks?state=active")
        worked = inbox.worker_items("tasks?state=done")
    except InboxError as exc:
        if str(exc) == "status 404":  # an inbox-api from before the workers
            working, worked = [], []
    return Seen(tasks, vault is not None, merged, more, working, worked)


# --- the rows


def _cut(text: str, limit: int) -> str:
    text = decisions.no_address(one_line(text))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _row(title: str, **more: Any) -> Row:
    row = {"title": _cut(title, MAX_TITLE) or "（題なし）"} | more
    return {key: value for key, value in row.items() if value not in (None, "")}


def _name(project: str) -> str:
    return _cut(project.split("/")[-1], MAX_TITLE)


def _of_matter(matter: Matter, text: Text | None, tag: str) -> Row:
    """What waits for the owner. What is to be decided is the model's sentence, which was checked
    against the material, or else the question as it is written in the state file."""
    who, title = _name(matter.project), matter.title.removesuffix(decisions.WAITS)
    decide = advice = weak = None
    if text is not None:
        title, decide, weak = text.title, text.decide, text.weak
        advice = None if text.recommend == decisions.NO_RECOMMENDATION else text.recommend
    elif matter.questions:
        decide = decisions.asking(matter.questions[0])
        advice = decisions.advice(matter.questions[0])
    if decide is not None and _cut(decide, MAX_TITLE) == _cut(title, MAX_TITLE):
        decide = None  # the title says it already
    for entry in matter.related:
        if entry.dedupe_key == matter.key:
            who += " #" + matter.key.rsplit("#", 1)[1]
    return _row(
        title,
        who=who,
        tag=tag,
        url=matter.url,
        since=matter.since.isoformat() if matter.since and matter.since != matter.as_of else None,
        decide=_cut(decide, MAX_TEXT) if decide else None,
        advice=_cut(advice, MAX_TEXT) if advice else None,
        weak=_cut(weak, MAX_TEXT) if weak else None,
        others=max(0, len(matter.questions or ()) - 1) or None,
    )


def _of_entry(entry: Entry, drafts: Mapping[str, int]) -> Row:
    item = drafts.get(entry.dedupe_key)
    return _row(
        entry.title,
        who=_cut(entry.headline, MAX_TITLE),
        text=_cut(entry.summary or "", MAX_TEXT),
        url=f"/?item={item}" if item else safe_url(entry.url),
        tag="go" if item else None,
    )


def _of_work(item: Mapping[str, Any], tag: str | None = None) -> Row:
    return _row(
        str(item["title"]),
        who=_name(str(item["worker"]["project"])),
        url=f"/?item={int(item['id'])}",
        tag=tag,
    )


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10]) if value else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Task:
    title: str
    start: date | None
    due: date | None
    doing: bool

    def row(self, tag: str | None = None) -> Row:
        return _row(
            self.title,
            due=self.due.isoformat() if self.due else None,
            start=self.start.isoformat() if self.start else None,
            tag=tag,
        )


# --- dealing them out


def deal(
    results: Mapping[str, Result],
    block: Block,
    seen: Seen,
    since: date,
    today: date,
    drafts: Mapping[str, int],
    cap: int = CAPS[0],
) -> dict[str, Any]:
    """The sections. Each is `n` (how many there are) and `rows` (at most `cap` of them)."""

    def section(rows: Sequence[Row], count: int | None = None, **more: Any) -> dict[str, Any]:
        return {"n": len(rows) if count is None else count, "rows": list(rows[:cap])} | more

    tasks = [
        Task(t.title, _day(t.start), _day(t.due), t.doing)
        for t in (seen.tasks.tasks if seen.tasks else ())
    ]
    close = [
        t for t in tasks if t.due and today - timedelta(days=LATE) <= t.due <= today
    ]  # of today, or late by a week at most: today's own first, then the latest to be late
    close.sort(key=lambda t: (today - t.due).days if t.due else 0)
    soon = [t for t in tasks if t.due and today < t.due <= today + timedelta(days=SOON)]
    soon.sort(key=lambda t: t.due or today)

    matters = [*block.picked, *((m, None) for m in block.rest)]
    waits = [(m, text) for m, text in matters if m.rank == decisions.STOPPED]
    outgoing = [(m, text) for m, text in matters if m.rank == decisions.OUTGOING]
    calm = [(m, text) for m, text in matters if m.rank == decisions.APPROVAL]

    # 今日やること: a date that is here, then what stands still without the owner, then a date
    # that is near. Fixed, so that the same morning always gives the same two.
    first: list[tuple[str, Any]] = [
        *(("today" if t.due == today else "late", t) for t in close),
        *(("waiting", pair) for pair in waits),
        *(("soon", t) for t in soon),
    ][:TODAY]
    placed = [thing for _, thing in first]
    cards = [
        {"why": why} | (thing.row() if isinstance(thing, Task) else _of_matter(*thing, "answer"))
        for why, thing in first
    ]

    def left(things: Sequence[Any]) -> list[Any]:
        return [t for t in things if not any(t is p for p in placed)]

    working = list(seen.working or ())
    late = [i for i in working if i["worker"].get("check_late")]
    hope = [t.row("doing" if t.doing else None) for t in left(close)]
    hope += [_of_matter(m, text, "answer") for m, text in left(waits)]
    hope += [_of_matter(m, text, "go") for m, text in outgoing]
    hope += [_of_work(i, "unchecked") for i in late]

    doing = [t for t in left(tasks) if t.doing and t not in close]
    decide = [
        # Of a session with nothing written about it, only that it waits is known.
        _of_matter(m, text, "answer" if m.title.endswith(decisions.WAITS) else "decide")
        for m, text in calm
    ]
    decide += [t.row("doing") for t in doing]

    others = [t for t in left(tasks) if not t.doing and t not in close]
    fresh = [
        t
        for t in others
        if t in soon or (t.start and t.start <= today and (t.due is None or t.due > today))
    ]
    fresh.sort(key=lambda t: (t.due or date.max, t.start or date.max))
    over = [t for t in others if t.due and t.due < today]
    undated = [t for t in others if t.due is None and t.start is None]
    unseen = seen.tasks.unseen if seen.tasks else 0
    ahead = len(others) - len(fresh) - len(over) - len(undated) + unseen

    def at(item: Mapping[str, Any]) -> str | None:
        """What it waits for, or None when it does not wait by itself."""
        progress = item["worker"].get("progress")
        if item["worker"].get("check_late") or progress == "answer":
            return None  # above: the owner's turn
        if progress in ("check", "preparing"):
            return str(progress)
        return "running" if item["state"] == "running" else "next"

    idle = [_of_work(i, tag) for i in working if (tag := at(i))]

    merged = [
        _row(e.title, who=_cut(e.headline.split("/")[-1], MAX_TITLE), url=safe_url(e.url))
        for e in sorted(seen.merged or (), key=lambda e: e.headline.split("#")[0].lower())
    ]
    finished = [
        _row(title, who="タスク")
        for title, day in (seen.tasks.done if seen.tasks else ())
        if (d := _day(day)) and since <= d < today
    ]
    worked = [_of_work(i) for i in seen.worked or () if since <= _local(i["updated_at"]) < today]

    covered = {e.dedupe_key for m, _ in matters for e in m.related}
    covered |= {e.dedupe_key for m in block.old for e in m.related}
    good = [r for r in results.values() if r.ok]
    action = [e for r in good for e in r.action if e.dedupe_key not in covered]
    info = [e for r in good for e in r.info if e.dedupe_key not in covered]

    missing = list(block.missing)
    missing += [NAMES.get(s, ORACLE) for s, r in results.items() if not r.ok]
    if seen.vault and seen.tasks is None:
        missing.append("タスク")
    if seen.merged is None:
        missing.append("昨日の merge")
    if seen.working is None or seen.worked is None:
        missing.append("作業役の作業")

    usage = [one_line(r.usage) for r in good if r.usage and one_line(r.usage)]
    if block.usage:
        usage.append(one_line(block.usage))
    dropped = block.dropped
    counts = {
        "late_tasks": len(over),
        "ahead_tasks": ahead,
        "undated_tasks": len(undated),
        "old": len(block.old),
        "merged": dropped.merged if dropped else 0,
        "no_question": dropped.no_question if dropped else 0,
    }
    return {
        "v": VERSION,
        "day": today.isoformat(),
        "since": since.isoformat(),
        "missing": list(dict.fromkeys(_cut(name, MAX_TITLE) for name in missing)),
        "today": cards,
        "done": section(
            [*merged, *finished, *worked],
            merge=len(merged),
            task=len(finished),
            work=len(worked),
            more=seen.more_merged,
        ),
        "hope": section(hope),
        "calm": section(decide, decide=len(calm)),
        "wait": section(idle),
        "new": section([t.row() for t in fresh]),
        "act": section(
            [_of_entry(e, drafts) for e in action], mail=all(e.kind == "mail" for e in action)
        ),
        "info": section([_of_entry(e, {}) for e in info]),
        "notes": [_cut(r.note, MAX_TEXT) for r in good if r.note and one_line(r.note)],
        "left": {name: n for name, n in counts.items() if n},
        "usage": [_cut(line, MAX_TEXT) for line in usage],
    }


def _local(value: str) -> date:
    return datetime.fromisoformat(value).astimezone(JST).date()


# --- the records


def lines(make: Callable[[int], Mapping[str, Any]]) -> list[str]:
    """The records to add to the digest item. `make` gives the cards for a number of rows."""
    room = MAX_COMMENT - len(PREFIX) - len(f"{MAX_PARTS}/{MAX_PARTS} ")
    for cap in CAPS:
        text = json.dumps(make(cap), ensure_ascii=False, separators=(",", ":"))
        parts = [text[n : n + room] for n in range(0, len(text), room)]
        if len(parts) <= MAX_PARTS:
            return [f"{PREFIX}{n}/{len(parts)} {part}" for n, part in enumerate(parts, 1)]
    return []  # the text says it all
