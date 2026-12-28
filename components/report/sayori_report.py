"""Tell SAYORI which Claude Code sessions of this host wait for the owner.

Runs once and ends; a timer starts it every minute (docs/waiting/DESIGN.md). It sends the whole
list each time, so a report that is lost is made good by the next one. No model is used, and
nothing of what is said in a session is sent.

Where it is set, every fifth minute also carries the state files that wait for the owner, for
「今日決めること」 of the morning digest (section 14 there).
"""

import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

LIST_SECONDS = 20
SEND_SECONDS = 10
NAME_MAX = 80
FOLDER_MAX = 40
SESSIONS_MAX = 200
ENDED = ("done", "failed", "stopped")
STATES_MINUTES = 5
STATES_FRESH = timedelta(days=3)  # what the digest reads (runner/sayori_runner/decisions.py)
STATES_AHEAD = timedelta(hours=1)
STATES_MAX = 50
STATE_BYTES = 30_000
FILE_BYTES = 1_000_000
STATES_BYTES = 300_000  # the inbox takes 512 KB in all
STATES_SCHEMA = "claude-handoff.status/1"
LOOPBACK = ("127.0.0.1", "localhost", "::1")


class Unreadable(Exception):
    """The list could not be read. The message is one of ours: it holds nothing of the list."""


class NotSent(Exception):
    """SAYORI did not take the report. The message has no address and no answer text."""

    def __init__(self, text: str, refused: bool = False) -> None:
        super().__init__(text)
        self.refused = refused  # it answered, with a failure


def _text(value: Any, longest: int = NAME_MAX) -> str | None:
    return value[:longest] if isinstance(value, str) and value else None


def read_list(claude: str) -> tuple[list[dict[str, Any]], bool]:
    """`claude agents --json --all`: the way the documentation gives to scripts. Without `--all`
    a background session leaves the list when its process ends, before its end was seen.

    The second value: whether every entry could be read."""
    try:
        done = subprocess.run(
            [claude, "agents", "--json", "--all"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=LIST_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise Unreadable("claude took too long") from None
    except OSError as exc:
        raise Unreadable(f"claude did not start ({type(exc).__name__})") from None
    if done.returncode != 0:
        raise Unreadable(f"claude ended with {done.returncode}")
    try:
        found = json.loads(done.stdout)
    except ValueError:
        raise Unreadable("the list is not JSON") from None
    if not isinstance(found, list):
        raise Unreadable("the list has another shape")
    known = [entry for entry in found if _known(entry)]
    return known, len(known) == len(found)


def fitting(known: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sessions that ended pile up: those that began first are left out, never one that may
    wait. The list does not say when a session ended."""
    ended = [e for e in known if e.get("status") is None and e.get("state") in ENDED]
    room = SESSIONS_MAX - (len(known) - len(ended))
    if room < 0:
        raise Unreadable("the list is too long")
    ended.sort(key=_started, reverse=True)
    dropped = {id(e) for e in ended[room:]}
    return [e for e in known if id(e) not in dropped]


def _started(entry: dict[str, Any]) -> float:
    value = entry.get("startedAt")
    return value if isinstance(value, int | float) else 0


def _id(entry: dict[str, Any]) -> Any:
    """A background session may not have its session ID yet; its short one is always there."""
    return entry.get("sessionId") or entry.get("id")


def _known(entry: Any) -> bool:
    return (
        isinstance(entry, dict)
        and isinstance(_id(entry), str)
        and isinstance(entry.get("cwd"), str)
        and any(isinstance(entry.get(k), str) for k in ("status", "state"))
    )


def _record(sessions: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """What Claude Code notes about a running session, for the link and for where the name is
    from. The documentation does not promise this file: without it, both are left out."""
    try:
        record = json.loads((sessions / f"{int(entry['pid'])}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not isinstance(record, dict) or record.get("sessionId") != entry.get("sessionId"):
        return {}
    return record


def describe(entry: dict[str, Any], sessions: Path) -> dict[str, Any]:
    record = _record(sessions, entry)
    # Until a session gets its name, the list gives the start of what it was asked: not to be sent.
    named = record.get("nameSource") is not None
    return {
        "id": _id(entry),
        "name": _text(entry.get("name")) if named else None,
        "folder": _text(Path(entry["cwd"]).name, FOLDER_MAX),
        "remote_id": _text(record.get("bridgeSessionId")),
        "status": _text(entry.get("status")),
        "waiting_for": _text(entry.get("waitingFor")),
        "state": _text(entry.get("state")),
    }


def left_out(entry: dict[str, Any], folders: list[Path]) -> bool:
    """The workers of MUSUBI and its main session: what they ask is in the inbox already."""
    cwd = Path(os.path.realpath(entry["cwd"]))
    return any(cwd == folder or folder in cwd.parents for folder in folders)


_FIELD = re.compile(r"^([a-z_]+):[ \t]*(.*)$", re.MULTILINE)
_SESSION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# What the digest uses. Only this is sent: a field or a section that is not named here stays.
_SENT_FIELDS = ("schema", "repo", "updated_at", "updated_by", "state", "next_action")
_LINKS = re.compile(r"^links:[ \t]*\n((?:[ \t]+-.*\n?)*)", re.MULTILINE)
_SENT_SECTION = re.compile(r"## (?:状況|未決事項|次の一手)")
_SECTION = re.compile(r"\s{0,3}#{1,2}\s")
_QUESTIONS = re.compile(r"^## 未決事項.*?(?=^## |\Z)", re.MULTILINE | re.DOTALL)  # as it is read
# A heading of any form, or a line with nothing else.
_RESUME = re.compile(
    r"(?!## 未決事項)[\s>]*#+\s.*再開手順|[\s>*_\d.)]*再開手順[\s*_:：]*$",
)
_FENCE = re.compile(r"\s*(`{3,}|~{3,})(.*)")
_REF = re.compile(
    r"([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})(?:#|/pull/|/issues/)(\d{1,10})(?!\d)"
)
_NAME = re.compile(r"[^\x00-\x1f\x7f/]{1,100}/[^\x00-\x1f\x7f/]{1,100}")


def waits(entry: dict[str, Any]) -> bool:
    return entry.get("status") == "waiting" or entry.get("state") == "blocked"


def _in_code(lines: list[str]) -> set[int]:
    """The lines of the code blocks. One that is never closed is none: its lines are read as
    headings like the others."""
    inside: set[int] = set()
    begin, mark = 0, ""
    for n, line in enumerate(lines):
        fence = _FENCE.match(line)
        if fence is None:
            continue
        run, rest = fence.groups()
        if not mark:
            if run[0] == "~" or "`" not in rest:  # else it opens and closes on one line
                begin, mark = n, run
        elif run[0] == mark[0] and len(run) >= len(mark) and not rest.strip():
            inside.update(range(begin, n + 1))
            mark = ""
    return inside


def _sections(body: str) -> str:
    """The sections that are sent. A heading of how to go on ends them wherever it stands."""
    lines = body.splitlines(keepends=True)
    code = _in_code(lines)
    kept, sending = [], False
    for n, line in enumerate(lines):
        if _RESUME.match(line):
            sending = False
        elif n not in code and _SECTION.match(line):
            sending = _SENT_SECTION.match(line) is not None
        if sending:
            kept.append(line)
    return "".join(kept)


def _state(path: Path, now: datetime, waiting: set[str]) -> tuple[datetime, str, bool] | None:
    """What the digest uses of a state file that waits for the owner. How to go on (commands,
    folders) stays here. The last value: whether every open question is in it. None: not one of
    them. Raises OSError or ValueError when it cannot be read."""
    if not path.is_file() or path.stat().st_size > FILE_BYTES:
        raise ValueError("not a file, or far too long")
    text = path.read_text(encoding="utf-8")
    parts = text.split("---\n", 2)
    if len(parts) != 3 or parts[0].strip():
        return None
    values = {name: value.strip().strip('"') for name, value in _FIELD.findall(parts[1])}
    if values.get("schema") != STATES_SCHEMA:
        return None
    written = datetime.fromisoformat(values.get("updated_at", ""))
    if written.tzinfo is None:
        raise ValueError("a time without its zone")
    if now - written > STATES_FRESH:
        return None
    if written - now > STATES_AHEAD:
        raise ValueError("written in the future")
    session = _SESSION.match(values.get("updated_by", ""))
    if values.get("state") != "waiting_human" and not (session and session.group() in waiting):
        return None
    fields = dict(_FIELD.findall(parts[1]))
    head = "".join(f"{name}: {fields[name]}\n" for name in _SENT_FIELDS if name in fields)
    if links := _LINKS.search(parts[1]):
        refs = [f"  - {repo}#{number}\n" for repo, number in _REF.findall(links.group(1))]
        head += "links:\n" + "".join(refs)
    sent = _sections(parts[2])
    every = _QUESTIONS.findall(sent) == _QUESTIONS.findall(parts[2])
    return written, f"---\n{head}---\n{sent}", every


def _paths(folder: Path) -> tuple[list[Path], bool]:
    """`*/*.md` of the folder, and whether all of it could be looked through. A link that leads
    out of the folder is not followed. Raises OSError when the folder itself cannot be read."""
    root, found, whole = folder.resolve(), [], True
    for below in sorted(folder.iterdir()):
        try:
            if below.is_dir():
                found += sorted(below.glob("*.md")) if os.access(below, os.R_OK | os.X_OK) else []
                whole = whole and os.access(below, os.R_OK | os.X_OK)
        except OSError:
            whole = False
    inside = [p for p in found if p.resolve().is_relative_to(root)]
    return inside, whole and len(inside) == len(found)


def read_states(
    folder: Path, now: datetime, waiting: set[str]
) -> tuple[list[dict[str, str]] | None, bool]:
    """The state files to send, the newest first (None: the folder cannot be read), and whether
    all of them could be read and had room."""
    try:
        paths, whole = _paths(folder)  # one that is not there is not an empty one
    except OSError:
        return None, False
    found = []
    for path in paths:
        name = f"{path.parent.name}/{path.stem}"
        try:
            state = _state(path, now, waiting)
        except (OSError, ValueError):
            whole = False
            continue
        if state is None:
            continue
        whole = whole and state[2]
        size = len(json.dumps(state[1], ensure_ascii=False).encode())
        if size > STATE_BYTES or not _NAME.fullmatch(name):
            whole = False
            continue
        found.append((state[0], size, {"name": name, "text": state[1]}))
    found.sort(key=lambda f: f[0], reverse=True)
    room, sent = STATES_BYTES, []
    for _, size, state in found[:STATES_MAX]:
        room -= size
        if room >= 0:
            sent.append(state)
    return sent, whole and len(sent) == len(found)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


# No proxy from the environment and no redirect: the token goes to the address set here only.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def send(url: str, token: str, report: dict[str, Any]) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps(report, ensure_ascii=False).encode("utf-8", "replace"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _opener.open(request, timeout=SEND_SECONDS) as answer:
            status = answer.status
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
    except (OSError, http.client.HTTPException) as exc:
        raise NotSent(f"no answer ({type(exc).__name__})") from None
    except ValueError:  # a host name that cannot be one: the message would hold it
        raise NotSent("the address cannot be used") from None
    if status != 200:
        raise NotSent(f"status {status}", refused=True)


def _settings(env: Mapping[str, str]) -> tuple[str, str]:
    """The address and the token. Raises ValueError with a message that holds neither."""
    url = env.get("SAYORI_REPORT_URL", "").strip()
    if not url and "SAYORI_REPORT_URL_FILE" in env:
        try:
            url = Path(env["SAYORI_REPORT_URL_FILE"]).read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            raise ValueError("SAYORI_REPORT_URL_FILE cannot be read") from None
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ValueError("the address cannot be used") from None
    if not url.isascii() or not url.isprintable() or " " in url:
        raise ValueError("the address cannot be used")
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):
        # The token would cross the network for anyone to read.
        raise ValueError("the address must be https (or http on this host)")
    try:
        token = Path(env.get("SAYORI_REPORT_TOKEN_FILE", "")).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        token = ""
    if not token.isascii() or not token.isprintable() or not token:
        raise ValueError("SAYORI_REPORT_TOKEN_FILE cannot be read, or holds no token")
    return url, token


def main(env: Mapping[str, str] = os.environ, now: float | None = None) -> int:
    try:
        url, token = _settings(env)
    except ValueError as exc:
        print(f"report: {exc}", file=sys.stderr)
        return 2
    home = Path(env.get("CLAUDE_CONFIG_DIR") or Path(env.get("HOME", "/")) / ".claude")
    folders = [
        Path(os.path.realpath(p)) for p in env.get("SAYORI_REPORT_EXCLUDE", "").split(":") if p
    ]
    code = 0
    now = time.time() if now is None else now
    sessions: list[dict[str, Any]] | None = None
    whole = True
    waiting: set[str] = set()
    try:
        found, whole = read_list(env.get("SAYORI_CLAUDE_BIN") or "claude")
        found = fitting([e for e in found if not left_out(e, folders)])
        sessions = [describe(e, home / "sessions") for e in found]
        waiting = {_id(e) for e in found if waits(e)}
    except Unreadable as exc:
        # Said to SAYORI too: an empty list would read as "nothing waits".
        print(f"report: {exc}", file=sys.stderr)
        code = 1
    if not whole:
        print("report: some entries of the list could not be read", file=sys.stderr)
        code = 1
    report: dict[str, Any] = {"sessions": sessions, "partial": not whole}
    if (folder := env.get("SAYORI_REPORT_STATES")) and int(now // 60) % STATES_MINUTES == 0:
        states, all_read = read_states(Path(folder), datetime.fromtimestamp(now, UTC), waiting)
        # Without the whole list, the files of sessions that wait may be missing among them.
        all_read = all_read and whole and sessions is not None
        report |= {"states": states, "states_partial": not all_read}
        if not all_read:
            # Not a failure of the report: the digest says so to the owner.
            print("report: some state files could not be read or sent", file=sys.stderr)
    try:
        try:
            send(url, token, report)
        except NotSent as exc:
            if not exc.refused or "states" not in report:
                raise
            # What waits is told all the same, when it is the state files that are not taken.
            print(f"report: not sent with the state files, {exc}", file=sys.stderr)
            code = 1
            send(url, token, {k: report[k] for k in ("sessions", "partial")})
    except NotSent as exc:
        print(f"report: not sent, {exc}", file=sys.stderr)
        code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
