"""Collecting from GitHub with `gh` (no model): PRs waiting for a decision, Issues where
KAGARI stopped, and notifications addressed to the user. Nothing is marked as read."""

import json
import os
import re
import subprocess
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote

from .collect import Collector, Entry, Result, failed

TIMEOUT_SECONDS = 60.0  # for one `gh` call
LIMIT = 100  # per kind
BLOCKED_LABEL = "kagari:blocked"
REASONS = ("review_requested", "mention", "assign")
PAGE_SIZE = 50  # the most the notifications API gives per page

_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
# What makes a line a record of an automatic decision: a clause and the oracle's version.
CLAUSE = re.compile(r"\.kumiki/oracle/[^\s#]+#[A-Za-z]+[0-9]+")
VERSION = re.compile(r"[（(]oracle [0-9a-f]{7,40}[）)]")
LINE_CHARS = 200
MAX_PAGES = 10  # of 100 rows: the search API gives 1000 rows at most
_API_REPO = re.compile(r"https://api\.github\.com/repos/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\Z")
_SUBJECT_PATHS = {"PullRequest": "pull", "Issue": "issues"}


class GhError(Exception):
    """`gh` could not be used. The message is a short fixed label (no output of `gh`)."""


def collector(owner: str, gh: str = "gh") -> Collector:
    """The GitHub collector for the repositories of `owner`. `gh` is the executable."""
    return lambda since: collect(owner, since, gh)


def collect(owner: str, since: datetime, gh: str = "gh") -> Result:
    try:
        prs, more_prs = _search(gh, "prs", owner, "pr", "pr", "--draft=false", fields=",isDraft")
        issues, more_issues = _search(
            gh, "issues", owner, "issue", "kagari", "--label", BLOCKED_LABEL
        )
        notifications, more_notifications = _notifications(gh, since)
    except GhError as exc:
        return failed(str(exc))
    standing = {entry.dedupe_key for entry in prs + issues}
    # A PR (or Issue) that is already listed is not listed again as a notification.
    notifications = [entry for key, entry in notifications if key not in standing]
    over = [
        label
        for label, more in (
            ("判断待ちの PR", more_prs),
            ("止まった Issue", more_issues),
            ("通知", more_notifications),
        )
        if more
    ]
    note = None
    if over:
        note = f"GitHub：{'・'.join(over)}は {LIMIT} 件までを載せています。ほかにもあります。"
    return Result(ok=True, action=tuple(prs + issues + notifications), note=note)


def _gh(gh: str, *args: str) -> Any:
    """Run `gh` once (no shell) and return its output as JSON."""
    env = dict(os.environ) | {"GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}
    try:
        done = subprocess.run(
            [gh, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise GhError("gh timed out") from None
    except OSError:
        raise GhError("gh not found") from None
    if done.returncode != 0:
        raise GhError(f"gh exited with {done.returncode}")
    try:
        return json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        raise GhError("gh output is not JSON") from None


def _shape(ok: bool) -> None:
    if not ok:
        raise GhError("gh output has an unexpected shape")


def _time(text: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise GhError("gh output has an unexpected shape") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def body(repo: str, number: str, gh: str = "gh") -> str:
    """The text of one PR or Issue."""
    row = _gh(gh, "api", f"repos/{repo}/issues/{number}")
    _shape(isinstance(row, dict))
    text = row.get("body")
    return text if isinstance(text, str) else ""


def finished(repo: str, number: str, gh: str = "gh") -> bool:
    """Is this PR or Issue merged or closed?"""
    row = _gh(gh, "api", f"repos/{repo}/issues/{number}")
    _shape(isinstance(row, dict) and row.get("state") in ("open", "closed"))
    return row["state"] == "closed"


def merged(owner: str, since: date, until: date, gh: str = "gh") -> tuple[list[Entry], bool]:
    """The PRs merged in the owner's repositories from `since` to `until`, both days of Japan
    included, the latest first. Returns (entries, there were more)."""
    days = f"{since.isoformat()}T00:00:00+09:00..{until.isoformat()}T23:59:59+09:00"
    query = f"user:{owner} is:pr is:merged merged:{days}"
    found: list[Entry] = []
    for row in _pages(
        gh, f"search/issues?q={quote(query, safe='')}&sort=updated&order=desc", items=True
    ):
        _shape(isinstance(row, dict))
        number, title, url = row.get("number"), row.get("title"), row.get("html_url")
        api = row.get("repository_url")
        match = _API_REPO.match(api) if isinstance(api, str) else None
        _shape(
            type(number) is int
            and isinstance(title, str)
            and isinstance(url, str)
            and match is not None
        )
        if len(found) == LIMIT:
            return found, True
        repo = match.group(1)
        found.append(Entry("pr", f"{repo} #{number}", title, url, f"github:pr:{repo}#{number}"))
    return found, False


def _search(
    gh: str, what: str, owner: str, key: str, kind: str, *filters: str, fields: str = ""
) -> tuple[list[Entry], bool]:
    """Open PRs or Issues in the owner's repositories. Returns (entries, there were more)."""
    rows = _gh(
        gh,
        "search",
        what,
        f"--owner={owner}",  # `=`: a value that starts with `-` cannot become an option
        "--state=open",
        *filters,
        f"--limit={LIMIT + 1}",
        "--json=number,title,url,repository,createdAt" + fields,
    )
    _shape(isinstance(rows, list))
    # The search already leaves drafts out; this holds even if it did not.
    rows = [row for row in rows if not (isinstance(row, dict) and row.get("isDraft") is True)]
    entries = []
    for row in rows[:LIMIT]:
        _shape(isinstance(row, dict))
        repo_field = row.get("repository")
        repo = repo_field.get("nameWithOwner") if isinstance(repo_field, dict) else None
        number, title, url = row.get("number"), row.get("title"), row.get("url")
        _shape(
            isinstance(repo, str)
            and _REPO.fullmatch(repo) is not None
            and isinstance(number, int)
            and not isinstance(number, bool)
            and isinstance(title, str)
            and isinstance(url, str)
        )
        entries.append(
            Entry(
                kind=kind,
                headline=f"{repo} #{number}",
                title=title,
                url=url,
                dedupe_key=f"github:{key}:{repo}#{number}",
                since=opened if isinstance(opened := row.get("createdAt"), str) else None,
            )
        )
    return entries, len(rows) > LIMIT


def _notifications(gh: str, since: datetime) -> tuple[list[tuple[str | None, Entry]], bool]:
    """Unread notifications addressed to the user and updated after `since`.

    Returns ([(key of the PR or Issue it is about, entry)], there were more).
    """
    stamp = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    threads: list[Any] = []
    page = 1
    while len(threads) <= LIMIT:
        # Unread only is the API's default. Newest first.
        rows = _gh(gh, "api", f"notifications?per_page={PAGE_SIZE}&page={page}&since={stamp}")
        _shape(isinstance(rows, list))
        threads.extend(rows)
        if len(rows) < PAGE_SIZE:
            break
        page += 1
    found = []
    for thread in threads[:LIMIT]:
        _shape(isinstance(thread, dict))
        thread_id, reason, updated = (
            thread.get("id"),
            thread.get("reason"),
            thread.get("updated_at"),
        )
        subject, repo_field = thread.get("subject"), thread.get("repository")
        _shape(
            isinstance(thread_id, str)
            and thread_id != ""
            and isinstance(reason, str)
            and isinstance(updated, str)
            and isinstance(subject, dict)
            and isinstance(repo_field, dict)
        )
        title, repo = subject.get("title"), repo_field.get("full_name")
        _shape(isinstance(title, str) and isinstance(repo, str) and _REPO.fullmatch(repo))
        updated_at = _time(updated)
        if reason not in REASONS or updated_at <= since:
            continue
        # `subject.url` is an API address; the page's address is built here from its number.
        number = None
        path = _SUBJECT_PATHS.get(subject.get("type"))
        api_url = subject.get("url")
        if path and isinstance(api_url, str):
            match = re.search(r"/(\d+)\Z", api_url)
            number = match.group(1) if match else None
        if number is None:
            headline, url, about = repo, f"https://github.com/{repo}", None
        else:
            headline = f"{repo} #{number}"
            url = f"https://github.com/{repo}/{path}/{number}"
            about = f"github:{'pr' if path == 'pull' else 'issue'}:{repo}#{number}"
        entry = Entry(
            kind="notification",
            headline=headline,
            title=title,
            url=url,
            dedupe_key=f"github:notification:{thread_id}",
        )
        found.append((about, entry))
    return found, len(threads) > LIMIT


def oracle_collector(owner: str, gh: str = "gh") -> Collector:
    """The collector of the records of automatic decisions (its own source, so that a failure
    is retried from its own previous time without repeating the rest of GitHub)."""
    return lambda since: collect_oracle(owner, since, gh)


def collect_oracle(owner: str, since: datetime, gh: str = "gh") -> Result:
    """Lines of comments written by `owner` after `since` that give a clause and an oracle
    version. They go to `info` only (no single items)."""
    try:
        entries, more = _oracle(gh, owner, since)
    except GhError as exc:
        return failed(str(exc))
    note = None
    if more:
        note = f"GitHub：自動の判断の記録は {LIMIT} 件までを載せています。ほかにもあります。"
    return Result(ok=True, info=tuple(entries), note=note)


def _pages(gh: str, path: str, *, items: bool) -> Any:
    """Yield the rows of every page (at most MAX_PAGES) of a list API."""
    sep = "&" if "?" in path else "?"
    for page in range(1, MAX_PAGES + 1):
        data = _gh(gh, "api", f"{path}{sep}per_page=100&page={page}")
        rows = data.get("items") if items and isinstance(data, dict) else data
        _shape(isinstance(rows, list))
        yield from rows
        if len(rows) < 100:
            return


def _oracle(gh: str, owner: str, since: datetime) -> tuple[list[Entry], bool]:
    since_utc = since.astimezone(UTC)
    stamp = since_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    query = f'user:{owner} ".kumiki/oracle" in:comments updated:>={since_utc:%Y-%m-%d}'
    path = f"search/issues?q={quote(query, safe='')}&sort=updated&order=desc"
    entries: list[Entry] = []
    for row in _pages(gh, path, items=True):
        _shape(isinstance(row, dict))
        number, api = row.get("number"), row.get("repository_url")
        match = _API_REPO.match(api) if isinstance(api, str) else None
        _shape(isinstance(number, int) and not isinstance(number, bool) and match is not None)
        repo = match.group(1)
        comments = _pages(gh, f"repos/{repo}/issues/{number}/comments?since={stamp}", items=False)
        for comment in comments:
            _shape(isinstance(comment, dict))
            cid, body, user = comment.get("id"), comment.get("body"), comment.get("user")
            created, url = comment.get("created_at"), comment.get("html_url")
            _shape(
                isinstance(cid, int)
                and not isinstance(cid, bool)
                and isinstance(body, str)
                and isinstance(created, str)
                and isinstance(url, str)
            )
            login = user.get("login") if isinstance(user, dict) else None
            if not isinstance(login, str) or login.lower() != owner.lower():
                continue
            if _time(created) <= since:
                continue
            for index, line in enumerate(body.splitlines(), start=1):
                if not (CLAUSE.search(line) and VERSION.search(line)):
                    continue
                text = line.strip()
                if len(text) > LINE_CHARS:
                    text = text[: LINE_CHARS - 1] + "…"
                entries.append(
                    Entry(
                        kind="oracle",
                        headline=f"{repo} #{number}",
                        title=text,
                        url=url,
                        dedupe_key=f"github:oracle:{cid}:{index}",
                    )
                )
                if len(entries) > LIMIT:
                    return entries[:LIMIT], True
    return entries, False
