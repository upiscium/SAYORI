"""Tell SAYORI which Claude Code sessions of this host wait for the owner.

Runs once and ends; a timer starts it every minute (docs/waiting/DESIGN.md). It sends the whole
list each time, so a report that is lost is made good by the next one. No model is used, and
nothing of what is said in a session is sent.
"""

import http.client
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

LIST_SECONDS = 20
SEND_SECONDS = 10
NAME_MAX = 80
FOLDER_MAX = 40
SESSIONS_MAX = 200
ENDED = ("done", "failed", "stopped")
LOOPBACK = ("127.0.0.1", "localhost", "::1")


class Unreadable(Exception):
    """The list could not be read. The message is one of ours: it holds nothing of the list."""


class NotSent(Exception):
    """SAYORI did not take the report. The message has no address and no answer text."""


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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


# No proxy from the environment and no redirect: the token goes to the address set here only.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def send(url: str, token: str, sessions: list[dict[str, Any]] | None, partial: bool) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps({"sessions": sessions, "partial": partial}, ensure_ascii=False).encode(
            "utf-8", "replace"
        ),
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
    if status != 200:
        raise NotSent(f"status {status}")


def _settings(env: Mapping[str, str]) -> tuple[str, str]:
    """The address and the token. Raises ValueError with a message that holds neither."""
    url = env.get("SAYORI_REPORT_URL", "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):
        # The token would cross the network for anyone to read.
        raise ValueError("SAYORI_REPORT_URL must be https (or http on this host)")
    try:
        token = Path(env.get("SAYORI_REPORT_TOKEN_FILE", "")).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        token = ""
    if not token.isascii() or not token.isprintable() or not token:
        raise ValueError("SAYORI_REPORT_TOKEN_FILE cannot be read, or holds no token")
    return url, token


def main(env: Mapping[str, str] = os.environ) -> int:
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
    sessions: list[dict[str, Any]] | None = None
    whole = True
    try:
        found, whole = read_list(env.get("SAYORI_CLAUDE_BIN") or "claude")
        found = fitting([e for e in found if not left_out(e, folders)])
        sessions = [describe(e, home / "sessions") for e in found]
    except Unreadable as exc:
        # Said to SAYORI too: an empty list would read as "nothing waits".
        print(f"report: {exc}", file=sys.stderr)
        code = 1
    if not whole:
        print("report: some entries of the list could not be read", file=sys.stderr)
        code = 1
    try:
        send(url, token, sessions, not whole)
    except NotSent as exc:
        print(f"report: not sent, {exc}", file=sys.stderr)
        code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
