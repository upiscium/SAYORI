"""HTTP routes of the talk with the owner (docs/talk/DESIGN.md)."""

from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from . import filed, limits, service, talk, topics
from .api import ActionIn, RequestIn, _path

# Shorter than the time a container has to stop (10 seconds).
WAIT_MAX = 8.0

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)]
Model = Literal["sonnet", "opus", "haiku"]
Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{8,100}$")]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MessageIn(_In):
    text: Text
    key: Key  # one for one press of the button
    # Only when the owner chose one just now. Else the talk goes on with the one it has.
    model: Model | None = None


class TakeIn(_In):
    wait: float = Field(default=0, ge=0, le=WAIT_MAX)


class JoinIn(_In):
    after: int = Field(ge=1, le=2**63 - 1)
    model: Model


class SessionIn(_In):
    model: Model
    handover: str = Field(max_length=100_000)
    why: str = Field(pattern=r"^[a-z]{1,20}$")


class LiveIn(_In):
    text: str = Field(max_length=200_000)


# 〔 and 〕 are what the talk role finds a topic by in what Claude writes.
TopicName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=40, pattern=r"^[^\r\n]*$"),
    AfterValidator(lambda name: name.replace("〔", "（").replace("〕", "）")),
]


Did = Annotated[
    list[Annotated[int, Field(ge=1, le=talk.MAX_STARTS)]], Field(max_length=talk.MAX_STARTS)
]


class ReplyIn(_In):
    n: int | None = Field(default=None, ge=1, le=1000)  # which one of the turn
    text: str = Field(min_length=1, max_length=200_000)
    topic: TopicName | None  # None: the talk role did not say
    answers: list[int] = Field(max_length=100)
    did: Did


class RepliesIn(_In):
    turn: int = Field(ge=1, le=2**63 - 1)  # its first message
    model: Model
    replies: list[ReplyIn] = Field(min_length=1, max_length=50)


class FinishIn(_In):
    session_id: int = Field(ge=1, le=2**63 - 1)
    sdk_id: str = Field(pattern=r"^[A-Za-z0-9-]{1,100}$")
    model: Model
    context: int = Field(ge=0, le=100_000_000)
    # One of the two. `text` is what a talk role of the version before says.
    text: str | None = Field(default=None, min_length=1, max_length=200_000)
    replies: list[ReplyIn] | None = Field(default=None, max_length=50)
    late: dict[int, Did] = Field(default={}, max_length=1000)
    read: int | None = Field(default=None, ge=1, le=2**63 - 1)

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.text is None) == (self.replies is None):
            raise ValueError("text or replies")
        return self


class DecisionIn(_In):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    quote: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=500)]


class KeyedRequestIn(RequestIn):
    key: Key


class DoneIn(KeyedRequestIn):
    result: str = Field(min_length=1, max_length=4000)
    actions: list[ActionIn] = Field(min_length=1, max_length=10)


class TopicIn(_In):
    name: TopicName
    now: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    next: Annotated[str, StringConstraints(strip_whitespace=True, max_length=150)]
    seen: int | None = Field(default=None, ge=1, le=2**63 - 1)


class TopicNameIn(_In):
    name: TopicName


class WindowIn(_In):
    used: float = Field(ge=0, le=10)  # 1.0 is all of it
    resets_at: float = Field(ge=0, le=1e11)


class LimitsIn(_In):
    five_hour: WindowIn | None = None
    seven_day: WindowIn | None = None


browser = APIRouter(prefix="/api/talk")
internal = APIRouter(prefix="/internal/talk")


def _hub(request: Request) -> talk.Hub:
    return request.app.state.talk


def _now(request: Request) -> float:
    return request.app.state.clock()


@browser.get("")
def read(
    request: Request,
    before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    hub = _hub(request)
    out = talk.page(_path(request), limit, before)
    now = _now(request)
    known = limits.view(_path(request), now)
    return out | {"live": hub.live, "here": hub.here(now), "limits": known}


@browser.post("/messages")
def post(request: Request, body: MessageIn, response: Response) -> dict[str, Any]:
    message_id, created = talk.post(_path(request), _now(request), body.key, body.text, body.model)
    _hub(request).ring()
    response.status_code = 201 if created else 200
    return {"id": message_id}


@browser.post("/messages/{message_id}/withdraw")
def withdraw(request: Request, message_id: int) -> dict[str, Any]:
    talk.withdraw(_path(request), message_id)
    return {"id": message_id}


@browser.get("/topics")
def topic_names(request: Request) -> list[str]:
    return topics.names(_path(request))


@browser.post("/messages/{message_id}/topic")
def fix_topic(request: Request, message_id: int, body: TopicNameIn) -> dict[str, Any]:
    """The reply is of another topic: the owner says of which."""
    try:
        return {"topic": filed.fix(_path(request), _now(request), message_id, body.name)}
    except service.Invalid as exc:
        raise HTTPException(422, str(exc)) from None


@browser.get("/decisions")
def decisions(request: Request) -> list[dict[str, Any]]:
    return talk.decisions(_path(request))


@browser.post("/decisions/{decision_id}/drop")
def drop_decision(request: Request, decision_id: int) -> dict[str, Any]:
    talk.drop_decision(_path(request), _now(request), decision_id)
    return {"id": decision_id}


@internal.post("/take")
def take(request: Request, body: TakeIn) -> dict[str, Any]:
    """Wait for a turn: `{"turn": null}` when there was none in that time."""
    hub = _hub(request)
    hub.seen = _now(request)
    if not hub.wait(body.wait):
        return {"turn": None}
    try:
        turn = talk.take(_path(request), _now(request))
    except BaseException:
        hub.ring()  # still there: the next call must look again
        raise
    hub.live = ""  # what came late from the answer before is no part of this one
    return {"turn": turn}


@internal.post("/join")
def join(request: Request, body: JoinIn) -> dict[str, Any]:
    """What came for the turn that goes on. It is asked often, and reads the database only when
    something was written."""
    hub = _hub(request)
    hub.seen = _now(request)
    if not hub.rang():
        return {"messages": []}
    try:
        return {"messages": talk.join(_path(request), body.after, body.model)}
    except BaseException:
        hub.ring()  # still there: the next call must look again
        raise


@internal.get("/handover")
def handover(request: Request) -> dict[str, Any]:
    return talk.handover(_path(request)) | {"topics": topics.handover(_path(request))}


@internal.post("/sessions", status_code=201)
def start_session(request: Request, body: SessionIn) -> dict[str, Any]:
    now = _now(request)
    return {"id": talk.start_session(_path(request), now, body.model, body.handover, body.why)}


@internal.put("/live")
def write_live(request: Request, body: LiveIn) -> dict[str, Any]:
    """What is written so far, for the screen. Not stored."""
    hub = _hub(request)
    hub.live, hub.seen = body.text, _now(request)
    return {"ok": True}


@internal.post("/reply")
def reply(request: Request, body: RepliesIn) -> dict[str, Any]:
    """What is answered so far. The turn goes on."""
    hub = _hub(request)
    replies = [r.model_dump() for r in body.replies]
    talk.reply(_path(request), _now(request), body.turn, body.model, replies)
    hub.live, hub.seen = "", _now(request)
    return {"ok": True}


@internal.post("/finish")
def finish(request: Request, body: FinishIn) -> dict[str, Any]:
    given = body.model_dump()
    if (text := given.pop("text")) is not None:
        given["replies"] = [{"text": text}]
    try:
        answer = talk.finish(_path(request), _now(request), **given)
    except service.Invalid as exc:
        raise HTTPException(422, str(exc)) from None
    _over(request)
    return {"id": answer}


@internal.post("/cut")
def cut(request: Request) -> dict[str, Any]:
    """The turn that goes on, if there is one, ends without an answer. A talk role that starts
    says this first."""
    _hub(request).leave()
    n = talk.cut(_path(request), _now(request), _hub(request).live)
    _over(request)
    return {"messages": n}


def _over(request: Request) -> None:
    hub = _hub(request)
    hub.live = ""
    hub.ring()  # something may have been written meanwhile


@internal.post("/decisions")
def decide(request: Request, body: DecisionIn) -> dict[str, Any]:
    try:
        return {"id": talk.decide(_path(request), _now(request), body.text, body.quote)}
    except service.Invalid as exc:
        raise HTTPException(422, str(exc)) from None


@internal.get("/search")
def search(
    request: Request, word: Annotated[str, Query(min_length=1, max_length=100)]
) -> list[dict[str, Any]]:
    return talk.search(_path(request), word)


@internal.get("/topics")
def list_topics(request: Request) -> list[dict[str, Any]]:
    return topics.listed(_path(request))


@internal.get("/topic")
def read_topic(request: Request, name: TopicName) -> dict[str, Any]:
    return topics.read(_path(request), name)


@internal.post("/topic")
def write_topic(request: Request, body: TopicIn) -> dict[str, Any]:
    try:
        return topics.write(
            _path(request), _now(request), body.name, body.now, body.next, body.seen
        )
    except service.Invalid as exc:
        raise HTTPException(422, str(exc)) from None


@internal.post("/topic/back")
def take_topic_back(request: Request, body: TopicNameIn) -> dict[str, Any]:
    return topics.back(_path(request), _now(request), body.name)


@internal.post("/requests")
def create_request(request: Request, body: KeyedRequestIn) -> dict[str, Any]:
    """Hand on a task, an event or an expense to what the ask field of the inbox does with it."""
    item_id = service.create_request(_path(request), body.text, key="talk:" + body.key)
    return {"id": item_id}


@internal.post("/requests/{item_id}/texts")
def add_text(request: Request, item_id: int, body: KeyedRequestIn) -> dict[str, Any]:
    """Hand a text of the owner to a request that was handed on before."""
    return {"how": service.add_text(_path(request), item_id, body.text, body.key)}


@internal.post("/done")
def record_done(request: Request, body: DoneIn) -> dict[str, Any]:
    """Keep what the talk role did itself with the tasks, so that the owner can undo it."""
    actions = [a.model_dump() for a in body.actions]
    key = "talk:" + body.key
    return {"id": service.record_request(_path(request), body.text, body.result, actions, key)}


@internal.put("/limits")
def put_limits(request: Request, body: LimitsIn) -> dict[str, Any]:
    limits.put(_path(request), _now(request), body.model_dump(exclude_none=True))
    return {"ok": True}
