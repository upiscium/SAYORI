"""HTTP routes of the worker tasks and asks (docs/worker/DESIGN.md)."""

import json
import unicodedata
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator

from . import shown, worker
from .api import _path

MAX_INPUT = 200_000  # characters
MAX_DEPTH = 50

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)]
Id = Annotated[int, Path(ge=1, le=2**63 - 1)]
Until = Literal["report", "change", "pr"]
ProjectName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
Answer = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


def _depth(value: Any) -> int:
    """How deeply lists and objects are nested, without recursion."""
    deepest, left = 0, [(value, 1)]
    while left:
        node, level = left.pop()
        if isinstance(node, dict | list):
            deepest = max(deepest, level)
            children = node.values() if isinstance(node, dict) else node
            left.extend((child, level + 1) for child in children)
    return deepest


def _plain(question: dict[str, Any]) -> bool:
    """A question is shown as it is, and its text is the key of the answer: nothing is rewritten."""
    texts = [question.get("question"), question.get("header")]
    for option in question.get("options", []):
        texts += [option.get(k) for k in ("label", "description", "preview")]
    return all(shown.title(t) == t for t in texts if isinstance(t, str))


def _options_fit(options: Any) -> bool:
    return isinstance(options, list) and all(
        isinstance(o, dict)
        and isinstance(o.get("label"), str)
        and all(isinstance(o.get(k), str | None) for k in ("description", "preview"))
        for o in options
    )


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskIn(_In):
    text: Text
    # The name of a project, not a path: where it is on the host is the worker's own setting.
    project: ProjectName
    dedupe_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,100}$")
    after_task_id: int | None = Field(default=None, ge=1, le=2**63 - 1)


class OrderIn(_In):
    text: Answer
    project: ProjectName
    key: str = Field(pattern=r"^[A-Za-z0-9._:-]{8,100}$")  # one for one press of the button
    after_task_id: int | None = Field(default=None, ge=1, le=2**63 - 1)


class SayIn(_In):
    """A text for the worker of a task that goes on, or the switch: one of them.

    `ahead`: the switch as the page of the version before has it."""

    key: str = Field(pattern=r"^[A-Za-z0-9._:-]{8,100}$")
    text: Answer | None = None
    ahead: StrictBool | None = None
    until: Until | None = None

    @model_validator(mode="after")
    def _one(self) -> "SayIn":
        if [self.text, self.ahead, self.until].count(None) != 2:
            raise ValueError("give one of text, ahead and until")
        return self


class TellIn(_In):
    """The same from the talk: what the human wrote there, and only a text."""

    key: str = Field(pattern=r"^talk-\d{1,19}-\d{1,3}$")
    text: Answer


class TakeIn(_In):
    close: StrictBool = False


class ReadIn(_In):
    ids: list[Annotated[int, Field(ge=1, le=2**63 - 1)]] = Field(max_length=1000)


class EndIn(_In):
    ahead: StrictBool
    choice: StrictBool
    until: Until | None = None


class StepIn(_In):
    """What the worker had to say when it went on by itself, and what it does next."""

    report: Text
    next: list[Answer] = Field(min_length=1, max_length=50)


class ProjectsIn(_In):
    names: list[ProjectName] = Field(max_length=100)


class SessionIn(_In):
    session_id: str = Field(pattern=r"^[A-Za-z0-9-]{1,100}$")


class FinishIn(_In):
    outcome: Literal["done", "failed"]
    text: Text


class AskIn(_In):
    task_id: int = Field(ge=1, le=2**63 - 1)
    tool_use_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,200}$")
    tool: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,199}$")
    input: dict[str, Any]
    ahead: StrictBool = False

    @model_validator(mode="after")
    def _shape(self) -> "AskIn":
        if self.ahead and self.tool != shown.PUBLISH_TOOL:
            raise ValueError("only going to GitHub can be allowed with the order")
        # What is stored must come back out: a deep or broken value would fail the whole list.
        if _depth(self.input) > MAX_DEPTH:
            raise ValueError("input is nested too deeply")
        if len(json.dumps(self.input, ensure_ascii=False)) > MAX_INPUT:
            raise ValueError("input is too large")
        if self.tool == worker.QUESTION_TOOL:
            questions = self.input.get("questions")
            if not isinstance(questions, list) or not questions:
                raise ValueError("a question needs questions")
            texts = [q.get("question") if isinstance(q, dict) else None for q in questions]
            if any(not isinstance(t, str) or not t.strip() for t in texts):
                raise ValueError("each question needs a text")
            if len(set(texts)) != len(texts):
                raise ValueError("the questions must differ")
            if not all(_options_fit(q.get("options", [])) for q in questions):
                raise ValueError("each option needs a label")
            if any(not _plain(q) for q in questions):
                raise ValueError("the questions have characters nobody sees")
        return self


class CheckIn(_In):
    task_id: int = Field(ge=1, le=2**63 - 1)
    tool_use_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,200}$")
    after_minutes: int = Field(ge=worker.CHECK_MINUTES[0], le=worker.CHECK_MINUTES[1], strict=True)
    what: Answer
    done_when: Answer
    # As it is: it must be the very text the human allowed.
    command: str | None = Field(default=None, min_length=1, max_length=4000)


class AskAnswerIn(_In):
    """Either the answers to the questions, or whether the operation is allowed."""

    answers: dict[str, Answer] | None = None
    allow: StrictBool | None = None
    reason: Answer | None = None

    @model_validator(mode="after")
    def _one(self) -> "AskAnswerIn":
        if (self.answers is None) == (self.allow is None):
            raise ValueError("give either answers or allow")
        if self.reason is not None and self.allow is not False:
            raise ValueError("a reason goes with a refusal only")
        return self


browser = APIRouter(prefix="/api/worker")
internal = APIRouter(prefix="/internal/worker")


def _answer(request: Request, ask_id: int, body: AskAnswerIn, via: str) -> dict[str, Any]:
    try:
        applied = worker.answer_ask(_path(request), ask_id, body.model_dump(exclude_none=True), via)
    except worker.Invalid as exc:
        raise HTTPException(422, str(exc)) from None
    return {"applied": applied, "item": worker.get(_path(request), ask_id, "worker_ask")}


@browser.post("/asks/{ask_id}/answer")
def browser_answer(request: Request, ask_id: int, body: AskAnswerIn) -> dict[str, Any]:
    return _answer(request, ask_id, body, "browser")


@internal.post("/asks/{ask_id}/answer")
def main_answer(request: Request, ask_id: int, body: AskAnswerIn) -> dict[str, Any]:
    """The answer the human gave in the main session, sent by its hook."""
    return _answer(request, ask_id, body, "main")


@browser.get("/projects")
def list_projects(request: Request) -> list[str]:
    return worker.projects(_path(request))


@browser.post("/tasks")
def order_task(request: Request, body: OrderIn, response: Response) -> dict[str, Any]:
    try:
        task_id, created = worker.order_task(
            _path(request), body.text, body.project, body.key, body.after_task_id
        )
    except worker.Invalid as exc:
        raise HTTPException(422, str(exc)) from None
    response.status_code = 201 if created else 200
    return worker.get(_path(request), task_id, "worker_task")


@browser.post("/tasks/{task_id}/cancel")
def cancel_task(request: Request, task_id: int) -> dict[str, Any]:
    worker.cancel_task(_path(request), task_id)
    return worker.get(_path(request), task_id, "worker_task")


def _readable(text: str | None) -> None:
    if text is None:
        return
    seen = [c for c in text if unicodedata.category(c)[0] != "C" and not c.isspace()]
    if not seen or "\0" in text:
        raise HTTPException(422, "nobody can read this text")


@browser.post("/tasks/{task_id}/texts")
def say(request: Request, task_id: Id, body: SayIn) -> dict[str, Any]:
    _readable(body.text)
    worker.say(
        _path(request), task_id, "own-" + body.key, "browser", body.text, body.ahead, body.until
    )
    return worker.get(_path(request), task_id, "worker_task")


@browser.post("/texts/{text_id}/withdraw")
def withdraw_text(request: Request, text_id: Id) -> dict[str, Any]:
    return worker.get(_path(request), worker.withdraw_text(_path(request), text_id), "worker_task")


@internal.post("/tasks/{task_id}/texts")
def tell(request: Request, task_id: Id, body: TellIn) -> dict[str, Any]:
    _readable(body.text)
    text_id, created = worker.say(_path(request), task_id, body.key, "talk", body.text)
    return {"id": text_id, "created": created}


@internal.post("/tasks/{task_id}/texts/take")
def take_texts(request: Request, task_id: Id, body: TakeIn) -> dict[str, Any]:
    return {"texts": worker.take_texts(_path(request), task_id, body.close)}


@internal.post("/tasks/{task_id}/texts/read")
def read_texts(request: Request, task_id: Id, body: ReadIn) -> dict[str, Any]:
    worker.read_texts(_path(request), task_id, body.ids)
    return {"id": task_id}


@internal.put("/tasks/{task_id}/end")
def set_end(request: Request, task_id: Id, body: EndIn) -> dict[str, Any]:
    worker.set_end(_path(request), task_id, body.ahead, body.choice, body.until)
    return {"id": task_id}


@internal.post("/tasks/{task_id}/steps")
def note_step(request: Request, task_id: Id, body: StepIn) -> dict[str, Any]:
    worker.note_step(_path(request), task_id, body.report, body.next)
    return {"id": task_id}


@internal.put("/projects")
def set_projects(request: Request, body: ProjectsIn) -> list[str]:
    worker.set_projects(_path(request), list(dict.fromkeys(body.names)))
    return worker.projects(_path(request))


@internal.post("/tasks/{task_id}/start")
def start_task(request: Request, task_id: int) -> dict[str, Any]:
    return {"first": worker.start_task(_path(request), task_id)}


@internal.post("/tasks/{task_id}/active")
def note_active(request: Request, task_id: int) -> dict[str, Any]:
    worker.note_active(_path(request), task_id)
    return {"id": task_id}


@internal.post("/tasks")
def create_task(request: Request, body: TaskIn, response: Response) -> dict[str, Any]:
    try:
        task_id, created = worker.create_task(
            _path(request), body.text, body.project, body.dedupe_key, body.after_task_id
        )
    except worker.Invalid as exc:
        raise HTTPException(422, str(exc)) from None
    response.status_code = 201 if created else 200
    return worker.get(_path(request), task_id, "worker_task")


@internal.get("/tasks")
def list_tasks(
    request: Request, state: Literal["requested", "active", "done", "failed"] = "active"
) -> list[dict[str, Any]]:
    states = worker.ACTIVE_TASK_STATES if state == "active" else (state,)
    return worker.list_items(_path(request), "worker_task", states)


@internal.put("/tasks/{task_id}/session")
def set_session(request: Request, task_id: int, body: SessionIn) -> dict[str, Any]:
    worker.set_session(_path(request), task_id, body.session_id)
    return worker.get(_path(request), task_id, "worker_task")


@internal.post("/tasks/{task_id}/finish")
def finish_task(request: Request, task_id: int, body: FinishIn) -> dict[str, Any]:
    worker.finish_task(_path(request), task_id, body.outcome, body.text)
    return worker.get(_path(request), task_id, "worker_task")


@internal.post("/asks")
def create_ask(request: Request, body: AskIn, response: Response) -> dict[str, Any]:
    try:
        json.dumps(body.input, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        # Not in the model: its error answer repeats the input, which cannot be sent back.
        raise HTTPException(422, "input is not valid text") from None
    try:
        ask_id, created = worker.create_ask(
            _path(request), body.task_id, body.tool_use_id, body.tool, body.input, body.ahead
        )
    except worker.Invalid as exc:
        raise HTTPException(422, str(exc)) from None
    response.status_code = 201 if created else 200
    return worker.get(_path(request), ask_id, "worker_ask")


@internal.get("/asks")
def list_asks(
    request: Request, state: Literal["open", "answered"] = "open"
) -> list[dict[str, Any]]:
    states = worker.OPEN_ASK_STATES if state == "open" else ("answered",)
    return worker.list_items(_path(request), "worker_ask", states)


@internal.get("/asks/{ask_id}")
def get_ask(request: Request, ask_id: int) -> dict[str, Any]:
    return worker.get(_path(request), ask_id, "worker_ask")


@internal.post("/asks/{ask_id}/resumed")
def resumed(request: Request, ask_id: int) -> dict[str, Any]:
    first = worker.mark_resumed(_path(request), ask_id)
    return {"first": first, "item": worker.get(_path(request), ask_id, "worker_ask")}


@internal.post("/checks")
def create_check(request: Request, body: CheckIn, response: Response) -> dict[str, Any]:
    try:
        check, created = worker.create_check(_path(request), **body.model_dump())
    except worker.NeedsGo as exc:
        raise HTTPException(403, str(exc)) from None
    response.status_code = 201 if created else 200
    return check


@internal.get("/checks/due")
def due_checks(request: Request) -> list[dict[str, Any]]:
    return worker.due_checks(_path(request))


@internal.post("/checks/{check_id}/resumed")
def take_check(request: Request, check_id: int) -> dict[str, Any]:
    return {"first": worker.take_check(_path(request), check_id)}


@internal.post("/checks/{check_id}/done")
def finish_check(request: Request, check_id: int) -> dict[str, Any]:
    worker.finish_check(_path(request), check_id)
    return {"id": check_id, "state": "done"}
