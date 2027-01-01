"""Calls to inbox-api (`/internal/worker/*`). Errors carry no text of the items."""

import asyncio
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any


class InboxError(Exception):
    pass


class Conflict(InboxError):
    """409: the item is not in a state that allows this."""


class NeedsGo(InboxError):
    """The owner must allow this first."""


class Missing(InboxError):
    """404: there is no such thing."""


class Refused(InboxError):
    """The values do not fit."""


TRIES = 3  # each may take 15 seconds


async def stored[T](call: Callable[[], T]) -> T:
    """Again when no answer came: the inbox may have stored it, and keeps one per tool call."""
    for _ in range(TRIES - 1):
        try:
            return call()
        except (NeedsGo, Refused, Conflict):
            raise
        except InboxError:
            await asyncio.sleep(1)
    return call()


class _Client:
    PREFIX = ""

    def __init__(self, url: str, token: str) -> None:
        self._base = url + self.PREFIX
        self._token = token
        # No proxy: the inbox is on this host.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _call(self, method: str, path: str, payload: Any = None) -> Any:
        req = urllib.request.Request(  # noqa: S310
            self._base + path,
            method=method,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with self._opener.open(req, timeout=15) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as exc:
            kinds = {403: NeedsGo, 404: Missing, 409: Conflict, 422: Refused}
            kind = kinds.get(exc.code, InboxError)
            raise kind(f"{method} status {exc.code}") from None
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise InboxError(f"{method} {type(exc).__name__}") from None


class Inbox(_Client):
    PREFIX = "/internal/worker"

    def create_task(
        self, text: str, project: str, key: str | None = None, after: int | None = None
    ) -> dict[str, Any]:
        """`after`: a task that ended, whose change this one starts from."""
        body = {"text": text, "project": project, "dedupe_key": key, "after_task_id": after}
        return self._call("POST", "/tasks", {k: v for k, v in body.items() if v is not None})

    def active_tasks(self) -> list[dict[str, Any]]:
        return self.tasks("active")

    def requested(self) -> list[dict[str, Any]]:
        """Ordered on the screen, and not started yet."""
        return self.tasks("requested")

    def tasks(self, state: str) -> list[dict[str, Any]]:
        return self._call("GET", f"/tasks?state={state}")

    def set_projects(self, names: list[str]) -> None:
        self._call("PUT", "/projects", {"names": names})

    def start(self, task_id: int) -> bool:
        """Take a task ordered on the screen. False when it was taken before."""
        return bool(self._call("POST", f"/tasks/{task_id}/start")["first"])

    def active(self, task_id: int) -> None:
        """Say that the worker did something just now, and nothing of what it did."""
        self._call("POST", f"/tasks/{task_id}/active")

    def tell(self, task_id: int, key: str, text: str) -> None:
        """Hand a text of the owner to the worker of a task that goes on."""
        self._call("POST", f"/tasks/{task_id}/texts", {"key": key, "text": text})

    def texts(self, task_id: int, close: bool = False) -> list[dict[str, Any]]:
        """What the owner wrote to the task and the worker has not read. `close`: the worker has
        ended, and when nothing is left, the inbox takes no text from here on."""
        return self._call("POST", f"/tasks/{task_id}/texts/take", {"close": close})["texts"]

    def texts_read(self, task_id: int, ids: list[int]) -> None:
        self._call("POST", f"/tasks/{task_id}/texts/read", {"ids": ids})

    def set_end(self, task_id: int, ahead: bool, choice: bool, until: str | None = None) -> None:
        """Whether the change goes to GitHub without a question, and whether the owner can say so
        on the screen. `until`: how far the task may go."""
        body = {"ahead": ahead, "choice": choice} | ({} if until is None else {"until": until})
        self._call("PUT", f"/tasks/{task_id}/end", body)

    def step(self, task_id: int, report: str, next_: list[str]) -> None:
        """The worker answered with `report`, and goes on with `next_` without a question."""
        body = {"report": report.strip()[:20000] or "（報告なし）", "next": next_}
        self._call("POST", f"/tasks/{task_id}/steps", body)

    def set_session(self, task_id: int, session_id: str) -> None:
        self._call("PUT", f"/tasks/{task_id}/session", {"session_id": session_id})

    def finish(self, task_id: int, outcome: str, text: str) -> None:
        body = {"outcome": outcome, "text": text.strip()[:20000] or "（要約なし）"}
        self._call("POST", f"/tasks/{task_id}/finish", body)

    def ask(
        self,
        task_id: int,
        tool_use_id: str,
        tool: str,
        tool_input: dict[str, Any],
        ahead: bool = False,
    ) -> dict[str, Any]:
        """`ahead`: the owner allowed it with the order itself. Kept as allowed, asked of nobody."""
        body = {"task_id": task_id, "tool_use_id": tool_use_id, "tool": tool, "input": tool_input}
        return self._call("POST", "/asks", body | ({"ahead": True} if ahead else {}))

    def check(self, task_id: int, tool_use_id: str, tool_input: dict[str, Any]) -> dict[str, Any]:
        """Schedule a check, or read the one this call made before."""
        body = tool_input | {"task_id": task_id, "tool_use_id": tool_use_id}
        return self._call("POST", "/checks", body)

    def due_checks(self) -> list[dict[str, Any]]:
        return self._call("GET", "/checks/due")

    def take_check(self, check_id: int) -> bool:
        return bool(self._call("POST", f"/checks/{check_id}/resumed")["first"])

    def finish_check(self, check_id: int) -> None:
        self._call("POST", f"/checks/{check_id}/done")

    def open_asks(self) -> list[dict[str, Any]]:
        return self._call("GET", "/asks?state=open")

    def get_ask(self, ask_id: int) -> dict[str, Any]:
        return self._call("GET", f"/asks/{ask_id}")

    def answer(self, ask_id: int, answer: dict[str, Any]) -> bool:
        """False when the ask had an answer already: that one stands."""
        return bool(self._call("POST", f"/asks/{ask_id}/answer", answer)["applied"])

    def answered(self) -> list[dict[str, Any]]:
        return self._call("GET", "/asks?state=answered")

    def resumed(self, ask_id: int) -> bool:
        return bool(self._call("POST", f"/asks/{ask_id}/resumed")["first"])


class TalkInbox(_Client):
    """The talk with the owner (`/internal/talk/*`)."""

    PREFIX = "/internal/talk"

    def take(self, wait: float) -> dict[str, Any] | None:
        """What the owner wrote and nobody answered, waiting for it for a while."""
        return self._call("POST", "/take", {"wait": wait})["turn"]

    def join(self, after: int, model: str) -> list[dict[str, Any]]:
        """What the owner wrote since the message `after`. It is part of the turn from now on."""
        return self._call("POST", "/join", {"after": after, "model": model})["messages"]

    def handover(self) -> dict[str, Any]:
        return self._call("GET", "/handover")

    def start_session(self, model: str, handover: str, why: str) -> int:
        body = {"model": model, "handover": handover, "why": why}
        return self._call("POST", "/sessions", body)["id"]

    def live(self, text: str) -> None:
        self._call("PUT", "/live", {"text": text})

    def add_to_request(self, number: int, text: str, key: str) -> str:
        """Hand a text of the owner to a request that was handed on before. Returns how the
        request stood (inbox-api, service.py, `add_text`)."""
        return self._call("POST", f"/requests/{number}/texts", {"text": text, "key": key})["how"]

    def reply(self, turn: int, model: str, replies: list[dict[str, Any]]) -> None:
        """What is answered so far. The turn goes on. The same `n` is kept once. `turn`: its first
        message, so that a call which arrives late does not end up in the next one."""
        self._call("POST", "/reply", {"turn": turn, "model": model, "replies": replies})

    def finish(
        self,
        session_id: int,
        sdk_id: str,
        model: str,
        context: int,
        answer: list[dict[str, Any]] | str,
        read: int,
        late: dict[int, list[int]] | None = None,
    ) -> None:
        """`answer`: its replies, or one text for an inbox of a version before. `read`: the last
        message Claude was given. What was added after it waits again. `late`: what was started
        after a reply that tells of it was sent, by the number of the reply."""
        body = {"session_id": session_id, "sdk_id": sdk_id, "model": model, "context": context}
        more = {"late": late} if late else {}
        what = {"text": answer} if isinstance(answer, str) else {"replies": answer}
        self._call("POST", "/finish", body | what | more | {"read": read})

    def cut(self) -> None:
        self._call("POST", "/cut")

    def decide(self, text: str, quote: str) -> None:
        self._call("POST", "/decisions", {"text": text, "quote": quote})

    def search(self, word: str) -> list[dict[str, Any]]:
        return self._call("GET", "/search?" + urllib.parse.urlencode({"word": word[:100]}))

    def topics(self) -> list[dict[str, Any]]:
        return self._call("GET", "/topics")

    def topic(self, name: str) -> dict[str, Any]:
        return self._call("GET", "/topic?" + urllib.parse.urlencode({"name": name}))

    def write_topic(self, name: str, now: str, next_: str, seen: int | None) -> dict[str, Any]:
        """`written` is false when the topic has a note that was not read: it comes back."""
        body = {"name": name, "now": now, "next": next_, "seen": seen}
        return self._call("POST", "/topic", body)

    def take_topic_back(self, name: str) -> dict[str, Any]:
        return self._call("POST", "/topic/back", {"name": name})

    def done(self, text: str, key: str, result: str, action: dict[str, Any]) -> int:
        """Keep what was done with a task, so that the owner can undo it."""
        body = {"text": text, "key": key, "result": result, "actions": [action]}
        return self._call("POST", "/done", body)["id"]

    def limits(self, windows: dict[str, dict[str, float]]) -> None:
        self._call("PUT", "/limits", windows)

    def request(self, text: str, key: str) -> int:
        """Hand it to the ask field of the inbox."""
        return self._call("POST", "/requests", {"text": text, "key": key})["id"]
