#!/usr/bin/env python3
"""CLI client for SAYORI (custom.sayori): take the waiting requests and deliver answers;
put an item into the user's inbox; read the inbox; ask SAYORI to do an errand the user asked for.

Made after custom.ritsu (see CONNECTOR.md):

- The bearer token comes from the platform's registered credential (nothing on disk); never
  printed, never on the command line.
- The address is fixed below; paths are built here from checked values, never from free input.
- Requests go through the runtime tailnet tunnel proxy (HTTPS_PROXY with the port replaced by
  3130), over HTTPS. The proxy value embeds a runtime credential and is never printed.
- One process = one request that changes something. No redirects, no automatic retry. Only
  `ask` and `ask-more` read again after their one request, to wait for the result.
"""

import argparse
import http.client
import json
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PROVIDER = "custom.sayori"
# Fixed address: HTTPS (port 443) on a registered host NAME, through the shared TLS front.
# Fill in at install time and keep it.
BASE = "https://<sayori-host-name>"
TIMEOUT_SECONDS = 45
MAX_ANSWER_BYTES = 256 * 1024 - 1024
REF = re.compile(r"[0-9a-f]{32}")
MAX_ASK_CHARS = 2000
WAIT_SECONDS = 120  # how long `ask` waits for SAYORI's result
POLL_SECONDS = 10
# Credential source. Default: the platform's registered credential. A mode-0600 file is used ONLY
# when SAYORI_TOKEN_FILE is set explicitly (development / tests).
TOKEN_FILE = (
    Path(os.environ["SAYORI_TOKEN_FILE"])
    if os.environ.get("SAYORI_TOKEN_FILE")
    else None
)
# With a token file only (development / tests): another address, on this machine.
DEV_BASE = os.environ.get("SAYORI_DEV_BASE") if TOKEN_FILE else None
REFUSED = {
    401: "the token is wrong or was changed. Re-register the credential.",
    404: "no such request, or the front does not forward /muse/.",
    409: "the request was already answered, or it expired; or the errand is not waiting for more.",
    411: "the request had no length.",
    413: "the answer is too large.",
    422: "the item or answer is not in the form SAYORI takes (see CONNECTOR.md).",
    429: "too many wrong tokens (closed for 15 minutes), or too many items or errands today.",
    503: "SAYORI has no token set for this connector, or it is down.",
}


class ConnectorError(RuntimeError):
    """A failure with no automatic replay."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ConnectorError("SAYORI redirected; verify the address before continuing")


def tunnel_proxy() -> str | None:
    """Derive the tailnet tunnel proxy from the runtime proxy env (port 3130). None = direct."""
    raw = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not raw:
        return None
    parts = urllib.parse.urlsplit(raw)
    if not parts.hostname:
        raise ConnectorError("HTTPS_PROXY is not a usable proxy URL")
    auth = ""
    if parts.username:
        auth = parts.username
        if parts.password:
            auth += ":" + parts.password
        auth += "@"
    return f"{parts.scheme}://{auth}{parts.hostname}:3130"


def platform_bearer() -> str:
    """The Authorization header VALUE ("Bearer <surrogate>") from the platform credential helper.

    TO BE WIRED BY THE MUSE SIDE, the same way as in custom.ritsu: the surrogate is placed in the
    request and the runtime substitutes the real token only for the registered host. The real
    value must never be printed or logged.
    """
    raise ConnectorError(
        "credential helper is not wired yet (see CONNECTOR.md, 'Token')"
    )


def read_token_file() -> str:
    try:
        st = TOKEN_FILE.stat()
    except OSError:
        raise ConnectorError("token file is missing or unreadable") from None
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.getuid():
        raise ConnectorError(
            "token file must be a regular file owned by you with mode 0600"
        )
    token = TOKEN_FILE.read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9+/=_-]{32,200}", token):
        raise ConnectorError("token file does not hold a token")
    return "Bearer " + token


def bearer() -> str:
    return read_token_file() if TOKEN_FILE else platform_bearer()


def base() -> str:
    if DEV_BASE:
        u = urllib.parse.urlsplit(DEV_BASE)
        if (
            u.scheme != "http"
            or u.hostname != "127.0.0.1"
            or u.path
            or u.query
            or u.username
        ):
            raise ConnectorError("SAYORI_DEV_BASE must be http://127.0.0.1:<port>")
        return DEV_BASE
    u = urllib.parse.urlsplit(BASE)
    if (
        u.scheme != "https"
        or not u.hostname
        or u.hostname.startswith("<")
        or u.port not in (None, 443)
        or u.username
        or u.password
        or u.path
        or u.query
        or u.fragment
    ):
        raise ConnectorError(
            "the address must stay the fixed SAYORI host (is BASE filled in?)"
        )
    return BASE


def call(path: str, payload: dict | None, method: str = "POST"):
    """One request under /muse/; returns the decoded JSON (None for an empty answer)."""
    url = (
        base() + "/muse/" + path
    )  # the address is checked before the credential is read
    headers = {"Accept": "application/json", "Authorization": bearer()}
    data = None
    if method == "POST":
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    proxy = None if DEV_BASE else tunnel_proxy()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"https": proxy} if proxy else {}), NoRedirect()
    )
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read()
            return json.loads(body) if body else None
    except urllib.error.HTTPError as error:
        hint = REFUSED.get(error.code, "the operation was not replayed.")
        raise ConnectorError(f"SAYORI returned HTTP {error.code}: {hint}") from None
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
        raise ConnectorError("request did not complete; it was not replayed") from None
    except ValueError:
        raise ConnectorError("SAYORI returned something that is not JSON") from None


def ask_text(path: Path) -> str:
    text = path.read_text(encoding="utf-8").strip()
    if not 1 <= len(text) <= MAX_ASK_CHARS:
        raise ConnectorError("the errand must be 1 to 2000 characters")
    return text


DONE = ("done", "failed", "needs_answer", "awaiting_go", "undone", "closed")


def shown(errand: dict, waited: bool, lost: bool = False) -> dict:
    """What 澪 needs: the state, SAYORI's last words, and whether the result is there.
    Only a state SAYORI is known to end in counts as a result; anything else is pending."""
    talk = errand.get("talk") if isinstance(errand.get("talk"), list) else []
    said = [
        t.get("body")
        for t in talk
        if isinstance(t, dict) and t.get("type") == "answered"
    ]
    state = errand.get("state")
    pending = lost or state not in DONE
    return {
        "id": errand.get("id"),
        "state": state,
        "result": None if pending or not said else said[-1],
        "pending": pending,
        "waited": waited,
    }


def wait_for(errand: dict, seconds: float, poll: float) -> dict:
    """Read the errand again until SAYORI has answered or the time is up (reads only).
    The errand exists from here on: a read that fails must not lose its id, or 澪 would
    ask again and the thing would be entered twice."""
    item_id = errand["id"]
    deadline = time.monotonic() + seconds
    waited = False
    while errand.get("state") not in DONE and time.monotonic() + poll <= deadline:
        time.sleep(poll)
        waited = True
        try:
            read = call(f"requests/{item_id}", None, "GET")
        except ConnectorError as error:
            read = error
        if not isinstance(read, dict):
            # Said on stderr (fixed words, no values), so that a wrong token or a front that
            # does not pass the read is not taken for "not done yet".
            why = read if isinstance(read, ConnectorError) else "not an errand"
            print(
                f"note: the errand was taken, but reading it failed ({why})",
                file=sys.stderr,
            )
            return shown(errand | {"id": item_id}, waited, lost=True)
        errand = read | {"id": item_id}
    return shown(errand, waited)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("take", help="print the waiting requests (each is handed out once)")
    answering = sub.add_parser("answer", help="deliver the answer to one request")
    answering.add_argument("--ref", required=True)
    answering.add_argument("--file", type=Path, required=True)
    putting = sub.add_parser(
        "put-item", help="put a notice or an approval item into the inbox"
    )
    putting.add_argument("--file", type=Path, required=True)
    sub.add_parser("list-items", help="print the inbox (titles and states)")
    getting = sub.add_parser("get-item", help="print one item of the inbox")
    getting.add_argument("--id", type=int, required=True)
    asking = sub.add_parser(
        "ask", help="ask SAYORI to do an errand, in the user's own words"
    )
    asking.add_argument("--file", type=Path, required=True)
    more = sub.add_parser(
        "ask-more", help="give the user's answer to SAYORI's question"
    )
    more.add_argument("--id", type=int, required=True)
    more.add_argument("--file", type=Path, required=True)
    result = sub.add_parser("ask-result", help="print where an errand stands")
    result.add_argument("--id", type=int, required=True)
    for waiting in (asking, more):
        waiting.add_argument("--wait", type=int, default=WAIT_SECONDS)
    args = parser.parse_args(argv)
    if args.command in ("ask", "ask-more", "ask-result"):
        if args.command != "ask" and args.id < 1:
            parser.error("--id must be the id that ask printed")
        if args.command == "ask-result":
            errand = call(f"requests/{args.id}", None, "GET")
        else:
            if not 0 <= args.wait <= 300:
                parser.error("--wait must be 0 to 300 seconds")
            path = (
                "requests" if args.command == "ask" else f"requests/{args.id}/followups"
            )
            errand = call(path, {"text": ask_text(args.file)})
        if not isinstance(errand, dict) or not isinstance(errand.get("id"), int):
            raise ConnectorError("SAYORI returned something that is not an errand")
        poll = (
            float(os.environ.get("SAYORI_POLL_SECONDS", POLL_SECONDS))
            if TOKEN_FILE
            else POLL_SECONDS
        )
        wait = 0 if args.command == "ask-result" else args.wait
        print(json.dumps(wait_for(errand, wait, poll), ensure_ascii=False))
        return 0
    if args.command == "list-items":
        print(json.dumps(call("items", None, "GET"), ensure_ascii=False))
        return 0
    if args.command == "get-item":
        if args.id < 1:
            parser.error("--id must be an item id from list-items")
        print(json.dumps(call(f"items/{args.id}", None, "GET"), ensure_ascii=False))
        return 0
    if args.command == "put-item":
        raw = args.file.read_bytes()
        if len(raw) > MAX_ANSWER_BYTES:
            parser.error("the item is too large")
        item = json.loads(raw)
        if not isinstance(item, dict):
            parser.error("the item must be a JSON object")
        print(json.dumps(call("items", item), ensure_ascii=False))
        return 0
    if args.command == "take":
        jobs = call("jobs/take", None)
        if not isinstance(jobs, list):
            raise ConnectorError("SAYORI returned something that is not a list")
        print(json.dumps(jobs, ensure_ascii=False))
        return 0
    if not REF.fullmatch(args.ref):
        parser.error("--ref must be the ref of a request from take")
    raw = args.file.read_bytes()
    if len(raw) > MAX_ANSWER_BYTES:
        parser.error("the answer is too large")
    answer = json.loads(raw)
    if not isinstance(answer, dict):
        parser.error("the answer must be a JSON object")
    call(f"jobs/{args.ref}/answer", {"answer": answer})
    print(json.dumps({"delivered": args.ref}))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ConnectorError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1) from None
