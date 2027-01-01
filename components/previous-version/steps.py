"""What the test does with one version of SAYORI (docs/self-change/DESIGN.md, 7.3).

Each version brings its own copy of this file: it speaks to its own inbox-api. `run.py` loads the
copy of the old version when it has one. Only the standard library, and only HTTP.
"""

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

PASSPHRASE = "previous version test"
INTERNAL_TOKEN = "previous-version-internal-token-0123456789"
HOST_TOKEN = "previous-version-host-token-0123456789"
ORIGIN = "http://inbox.test"
QUESTION = {"questions": [{"question": "どちら？", "options": [{"label": "A"}, {"label": "B"}]}]}
CHECK_TOOL = "mcp__musubi__check_later"


class Failed(Exception):
    """This version did not do what it must with the data it was given."""


def need(ok: bool, text: str) -> None:
    if not ok:
        raise Failed(text)


class Api:
    def __init__(self, url: str) -> None:
        self.url = url
        self.cookie = ""
        self.call("POST", "/api/session", {"passphrase": PASSPHRASE})

    def call(self, method: str, path: str, body: Any = None, token: str = INTERNAL_TOKEN) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data, method=method)
        req.add_header("Content-Type", "application/json")
        if path.startswith("/api/"):
            req.add_header("Origin", ORIGIN)
            req.add_header("Cookie", self.cookie)
        else:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                if res.headers.get("Set-Cookie"):
                    self.cookie = res.headers["Set-Cookie"].split(";")[0]
                text = res.read()
        except urllib.error.HTTPError as exc:
            raise Failed(f"{method} {path}: status {exc.code} {exc.read()[:200]!r}") from None
        return json.loads(text) if text else None

    def get(self, path: str) -> Any:
        return self.call("GET", path)

    def post(self, path: str, body: Any = None) -> Any:
        return self.call("POST", path, {} if body is None else body)

    def item(self, i: int) -> dict[str, Any]:
        return self.get(f"/api/items/{i}")


def seed(api: Api, tag: str) -> dict[str, Any]:
    """Leave one of each thing that waits. Returns their ids."""

    def approval(name: str) -> int:
        body = {"kind": "approval", "title": name, "source": "manual", "body": "本文"}
        more = {"draft": "下書き", "dedupe_key": f"{tag}-{name}"}
        return api.post("/internal/items", body | more)["id"]

    def task(name: str) -> int:
        body = {"text": f"{tag} {name}", "project": "SAYORI"}
        i = api.post("/internal/worker/tasks", body)["id"]
        api.call("PUT", f"/internal/worker/tasks/{i}/session", {"session_id": f"{tag}-{name}"})
        return i

    def ask(task_id: int, call: str, tool: str, given: dict[str, Any]) -> int:
        body = {"task_id": task_id, "tool_use_id": f"{tag}_{call}", "tool": tool, "input": given}
        return api.post("/internal/worker/asks", body)["id"]

    ids: dict[str, Any] = {"approval": approval("approval"), "returned": approval("returned")}
    back = {"base_version": 1, "instruction": "短く"}
    api.post(f"/api/items/{ids['returned']}/returns", back)
    ids["request"] = api.post("/api/requests", {"text": f"{tag} 頼む"})["id"]
    more = {"text": "PayPayで", "key": f"talk-{tag}-more"}
    api.post(f"/internal/talk/requests/{ids['request']}/texts", more)

    ids["asking"] = task("asking")
    ids["question"] = ask(ids["asking"], "question", "AskUserQuestion", QUESTION)
    where = f"/api/worker/tasks/{ids['asking']}/texts"
    api.post(where, {"text": "幅が狭い時も見て", "key": f"{tag}-own-text"})
    api.post(where, {"until": "change", "key": f"{tag}-own-switch"})
    step = {"report": "原因が分かった", "next": ["直す"]}
    api.post(f"/internal/worker/tasks/{ids['asking']}/steps", step)
    ids["wanting"] = task("wanting")
    ids["permission"] = ask(ids["wanting"], "permission", "Bash", {"command": "git push"})
    ids["stopped"] = task("stopped")
    ids["answered"] = ask(ids["stopped"], "answered", "Bash", {"command": "git push"})
    api.post(f"/api/worker/asks/{ids['answered']}/answer", {"allow": True})
    ids["checking"] = task("checking")
    check = {"task_id": ids["checking"], "tool_use_id": f"{tag}_check", "after_minutes": 60}
    check |= {"what": "CI の結果", "done_when": "成功か失敗"}
    ids["check"] = api.post("/internal/worker/checks", check)["id"]

    ids["ended"] = task("ended")
    api.post(f"/internal/worker/tasks/{ids['ended']}/finish", {"outcome": "done", "text": "済んだ"})
    api.call("PUT", "/internal/worker/projects", {"names": ["SAYORI"]})
    order = {"text": f"{tag} 続き", "project": "SAYORI", "key": f"{tag}-follow-up"}
    ids["ordered"] = api.post("/api/worker/tasks", order | {"after_task_id": ids["ended"]})["id"]

    ids["session"] = f"{tag}-session"
    said = {"text": f"{tag} 話す", "key": f"{tag}-message"}
    ids["said"] = api.post("/api/talk/messages", said)["id"]
    return ids


def said(api: Api, message_id: int) -> dict[str, Any]:
    return next(m for m in api.get("/api/talk")["messages"] if m["id"] == message_id)


def report(api: Api, sessions: list[str]) -> None:
    """The host's list is told whole each time."""
    waits = [
        {"id": s, "name": s, "folder": "f", "status": "waiting", "waiting_for": "input needed"}
        for s in sessions
    ]
    api.call("POST", "/hosts/report", {"sessions": waits}, HOST_TOKEN)


# Read to compare: the same version must see the same before and after the newer one had the file.
def snapshot(api: Api, ids: dict[str, Any]) -> dict[str, Any]:
    seen = {k: api.item(v) for k, v in ids.items() if k not in ("check", "session", "said")}
    waits = api.get("/api/hosts/waiting")["waiting"]
    seen["session"] = [s for s in waits if s["id"] == ids["session"]]
    if "said" in ids:  # the version before may not have the talk
        seen["said"] = said(api, ids["said"])
    return seen


def go_on(api: Api, ids: dict[str, Any]) -> None:
    """After `watch`: bring all that `seed` left to its end. The times are past (`run.py`)."""

    def state(name: str, expected: str) -> None:
        found = api.item(ids[name])["state"]
        need(found == expected, f"{name}: state is {found}, not {expected}")

    def finish(name: str) -> None:
        api.post(
            f"/internal/worker/tasks/{ids[name]}/finish", {"outcome": "done", "text": "済んだ"}
        )
        state(name, "done")

    def resumed(name: str) -> None:
        first = api.post(f"/internal/worker/asks/{ids[name]}/resumed")["first"]
        need(first is True, f"{name}: was taken before")

    due = [c["id"] for c in api.get("/internal/worker/checks/due")]
    need(ids["check"] in due, "the check that is due is not in the list")
    waiting = [s["id"] for s in api.get("/internal/hosts/waiting")["waiting"]]
    need(ids["session"] in waiting, "the waiting session is not in the list")

    answers = {"answers": {"どちら？": "A"}}
    api.post(f"/api/worker/asks/{ids['question']}/answer", answers)
    resumed("question")
    finish("asking")
    api.post(f"/api/worker/asks/{ids['permission']}/answer", {"allow": True})
    resumed("permission")
    finish("wanting")
    resumed("answered")
    finish("stopped")
    api.post(f"/internal/worker/checks/{ids['check']}/resumed")
    api.post(f"/internal/worker/checks/{ids['check']}/done")
    finish("checking")
    first = api.post(f"/internal/worker/tasks/{ids['ordered']}/start")["first"]
    need(first is True, "the ordered task was started before")
    finish("ordered")

    api.post(f"/internal/items/{ids['returned']}/revisions", {"base_version": 1, "body": "短い"})
    state("returned", "awaiting_go")
    api.post(f"/api/items/{ids['approval']}/go", {"base_version": 1})
    state("approval", "go_given")
    api.post(f"/internal/items/{ids['approval']}/sent")
    # `work` took it, and its Claude (a stand-in, `run.py`) had no answer.
    state("request", "failed")

    turn = api.post("/internal/talk/take")["turn"]
    if turn is not None:  # all that was said is one turn, which the first of the calls has
        talk = {"model": "sonnet", "handover": "", "why": "first"}
        answer = {
            "session_id": api.post("/internal/talk/sessions", talk)["id"],
        }
        sent = {"n": 1, "text": "見ます", "topic": "控え", "answers": [ids["said"]], "did": []}
        api.post(
            "/internal/talk/reply",
            {"turn": turn["messages"][0]["id"], "model": "sonnet", "replies": [sent]},
        )
        reply = {"text": "はい", "topic": "控え", "answers": [ids["said"]], "did": []}
        answer |= {"sdk_id": "abc", "model": "sonnet", "context": 1, "replies": [reply]}
        api.post("/internal/talk/finish", answer)
    need(said(api, ids["said"])["state"] == "done", "what was said has no answer")


# The commands the timers run, and the ids each must tell about (keys of `seed`).
WATCHES = {
    "worker-watch": ("question", "permission", "answered", "ordered", "checking", "ended"),
    "ask-watch": ("request",),
    "session-watch": ("session",),
}


def watch(
    ids: list[dict[str, Any]], runner: Callable[[str], int], told: Callable[[], list[Any]]
) -> None:
    """Run the timers' commands once: each must work, and tell of everything that waits."""
    for command, keys in WATCHES.items():
        before = len(told())
        code = runner(command)
        need(code == 0, f"{command}: exit code {code}")
        news = told()[before:]
        if command == "session-watch":
            text = json.dumps(news, ensure_ascii=False)
            missing = [i["session"] for i in ids if i["session"] not in text]
            need(not missing, f"{command}: did not tell about {missing}")
        else:
            expected = len(ids) * len(keys)
            need(len(news) == expected, f"{command}: told {len(news)} times, not {expected}")
    need(runner("work") == 0, "work: failed")
