"""HTTP routes."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator

from . import jobs, queries, service

Kind = Literal["notice", "approval"]
Source = Literal["gmail", "github", "slack", "discord", "sayori", "manual", "muse"]
ListKind = Literal["notice", "approval", "request", "worker_task", "worker_ask"]
State = Literal[
    "unread", "read", "awaiting_go", "revising", "go_given", "sent", "send_failed", "closed",
    "requested", "done", "failed", "needs_answer", "undo_requested", "undone",
    "running", "waiting", "answered", "resumed",
]  # fmt: skip


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DraftIn(_In):
    base_version: int
    body: str


class ReturnIn(_In):
    base_version: int
    instruction: str


class GoIn(_In):
    base_version: int


class CloseIn(_In):
    reason: str | None = None


class ItemIn(_In):
    kind: Kind
    title: str
    source: Source
    source_ref: str | None = None
    body: str
    draft: str | None = None
    dedupe_key: str | None = None
    actor: Literal["human", "sayori"] = "sayori"


class RevisionIn(_In):
    base_version: int
    body: str


class DetailIn(_In):
    detail: str | None = None


class CommentIn(_In):
    body: str = Field(min_length=1, max_length=4000)


class ArchiveIn(_In):
    ids: list[StrictInt] = Field(min_length=1, max_length=200)


class JobIn(_In):
    kind: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    request: dict[str, Any]
    ttl_seconds: int = Field(default=jobs.DEFAULT_TTL, ge=60, le=3600)
    item_id: StrictInt | None = Field(default=None, ge=1, le=2**63 - 1)


class AnswerIn(_In):
    answer: dict[str, Any]


class RequestIn(_In):
    """What the human asks for: 1 to 2000 characters once the ends are trimmed."""

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class ActionIn(_In):
    kind: Literal[
        "calendar_create",
        "calendar_update",
        "calendar_delete",
        "task_create",
        "task_update",
        "task_done",
        "ledger_add",
    ]
    target: str = Field(min_length=1, max_length=1000)
    summary: str = Field(min_length=1, max_length=1000)
    before: dict[str, Any] | None = None


# expected_state -> the outcomes the runner may report in it.
RESULT_OUTCOMES = {
    "requested": ("done", "failed", "needs_answer", "needs_go"),
    "go_given": ("done", "failed"),
    "undo_requested": ("undone", "undo_failed"),
}
# The pairs that may carry operations. `needs_go` must carry at least one.
RESULT_WITH_ACTIONS = {("requested", "done"), ("requested", "needs_go"), ("go_given", "done")}


class ResultIn(_In):
    expected_state: Literal["requested", "go_given", "undo_requested"]
    outcome: Literal["done", "failed", "needs_answer", "needs_go", "undone", "undo_failed"]
    text: str = Field(min_length=1, max_length=4000)
    actions: list[ActionIn] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _pair(self) -> "ResultIn":
        pair = (self.expected_state, self.outcome)
        if self.outcome not in RESULT_OUTCOMES[self.expected_state]:
            raise ValueError("outcome does not fit expected_state")
        if self.actions and pair not in RESULT_WITH_ACTIONS:
            raise ValueError("this outcome takes no actions")
        if self.outcome == "needs_go" and not self.actions:
            raise ValueError("needs_go needs at least one action")
        return self


MUSE_ITEMS_PER_DAY = 50  # notices and approval items; her requests are not counted here
MUSE_REQUESTS_PER_DAY = 30


class MuseItemIn(_In):
    """What 澪 may put in. She cannot choose the source, and her key gets a prefix."""

    kind: Kind
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=20000)
    draft: str | None = Field(default=None, min_length=1, max_length=20000)
    dedupe_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,100}$")
    source_ref: str | None = Field(default=None, pattern=r"^https://[^\s]{1,490}$")


def _path(request: Request) -> str:
    return request.app.state.db_path


browser = APIRouter(prefix="/api")
internal = APIRouter(prefix="/internal")
muse = APIRouter(prefix="/muse")


@browser.get("/items")
def list_items(
    request: Request,
    kind: ListKind | None = None,
    state: State | None = None,
    archived: bool = False,
) -> dict[str, Any]:
    return queries.list_items(_path(request), kind, state, archived)


@browser.post("/items/archive")
def archive_items(request: Request, body: ArchiveIn) -> dict[str, Any]:
    return service.archive_items(_path(request), body.ids)


@browser.post("/items/archive-read")
def archive_read(request: Request) -> dict[str, Any]:
    return {"archived": service.archive_read(_path(request))}


@browser.post("/requests", status_code=201)
def create_request(request: Request, body: RequestIn) -> dict[str, Any]:
    item_id = service.create_request(_path(request), body.text)
    return queries.get_item(_path(request), item_id)


@browser.get("/items/{item_id}")
def get_item(request: Request, item_id: int) -> dict[str, Any]:
    return queries.get_item(_path(request), item_id)


@browser.post("/items/{item_id}/read")
def read(request: Request, item_id: int) -> dict[str, Any]:
    service.mark_read(_path(request), item_id)
    return queries.get_item(_path(request), item_id)


@browser.put("/items/{item_id}/draft")
def edit_draft(request: Request, item_id: int, body: DraftIn) -> dict[str, Any]:
    service.edit_draft(_path(request), item_id, body.base_version, body.body)
    return queries.get_item(_path(request), item_id)


@browser.post("/items/{item_id}/returns")
def return_item(request: Request, item_id: int, body: ReturnIn) -> dict[str, Any]:
    service.return_item(_path(request), item_id, body.base_version, body.instruction)
    return queries.get_item(_path(request), item_id)


@browser.delete("/items/{item_id}/returns/current")
def cancel_return(request: Request, item_id: int) -> dict[str, Any]:
    service.cancel_return(_path(request), item_id)
    return queries.get_item(_path(request), item_id)


@browser.post("/items/{item_id}/go")
def go(request: Request, item_id: int, body: GoIn) -> dict[str, Any]:
    service.give_go(_path(request), item_id, body.base_version)
    return queries.get_item(_path(request), item_id)


@browser.post("/items/{item_id}/close")
def close(request: Request, item_id: int, body: CloseIn | None = None) -> dict[str, Any]:
    service.close_item(_path(request), item_id, body.reason if body else None)
    return queries.get_item(_path(request), item_id)


@browser.post("/items/{item_id}/followups")
def followup(request: Request, item_id: int, body: RequestIn) -> dict[str, Any]:
    service.add_followup(_path(request), item_id, body.text)
    return queries.get_item(_path(request), item_id)


@browser.post("/items/{item_id}/undo")
def undo(request: Request, item_id: int) -> dict[str, Any]:
    service.request_undo(_path(request), item_id)
    return queries.get_item(_path(request), item_id)


@browser.post("/items/{item_id}/archive")
def archive(request: Request, item_id: int) -> dict[str, Any]:
    service.archive_item(_path(request), item_id)
    return queries.get_item(_path(request), item_id)


@browser.delete("/items/{item_id}/archive")
def unarchive(request: Request, item_id: int) -> dict[str, Any]:
    service.unarchive_item(_path(request), item_id)
    return queries.get_item(_path(request), item_id)


@internal.post("/items")
def create_item(request: Request, body: ItemIn, response: Response) -> dict[str, Any]:
    data = body.model_dump()
    if (body.kind == "approval") != (body.draft is not None):
        raise HTTPException(422, "draft is required for approval items only")
    item_id, created = service.create_item(_path(request), data)
    response.status_code = 201 if created else 200
    return queries.get_item(_path(request), item_id)


@internal.get("/returns")
def open_returns(
    request: Request, state: Annotated[Literal["open"], Query()] = "open"
) -> list[dict[str, Any]]:
    return queries.open_returns(_path(request))


@internal.post("/items/{item_id}/revisions")
def revisions(request: Request, item_id: int, body: RevisionIn) -> dict[str, Any]:
    became_current = service.deliver_revision(_path(request), item_id, body.base_version, body.body)
    return {"current": became_current, "item": queries.get_item(_path(request), item_id)}


@internal.get("/items")
def maker_items(
    request: Request,
    state: Literal["go_given", "awaiting_go", "any"] = "go_given",
    source: Source | None = None,
    kind: Kind | None = None,
    created_after: Annotated[datetime | None, Query()] = None,
) -> list[dict[str, Any]]:
    """With no parameters: the items GO was given to. `state=any` drops the state filter."""
    after = None
    if created_after is not None:
        if created_after.tzinfo is None:
            raise HTTPException(422, "created_after needs a time zone")
        after = created_after.astimezone(UTC).isoformat(timespec="microseconds")
    return queries.list_filtered(
        _path(request), None if state == "any" else state, source, kind, after
    )


@internal.get("/items/latest")
def latest_item(
    request: Request, key_prefix: Annotated[str, Query(min_length=1)]
) -> dict[str, Any]:
    return queries.latest_item_by_key_prefix(_path(request), key_prefix)


@internal.get("/items/by-key/{dedupe_key}")
def get_item_by_key(request: Request, dedupe_key: str) -> dict[str, Any]:
    return queries.get_item_by_key(_path(request), dedupe_key)


@internal.get("/items/{item_id}")
def get_item_by_id(request: Request, item_id: int) -> dict[str, Any]:
    return queries.get_item(_path(request), item_id)


@internal.post("/items/{item_id}/notified")
def notified(request: Request, item_id: int) -> dict[str, Any]:
    first = service.record_notified(_path(request), item_id)
    return {"first": first, "item": queries.get_item(_path(request), item_id)}


@internal.post("/items/{item_id}/comments")
def comments(request: Request, item_id: int, body: CommentIn) -> dict[str, Any]:
    service.add_comment(_path(request), item_id, body.body)
    return queries.get_item(_path(request), item_id)


@internal.post("/items/{item_id}/sent")
def sent(request: Request, item_id: int, body: DetailIn | None = None) -> dict[str, Any]:
    service.record_sent(_path(request), item_id, True, body.detail if body else None)
    return queries.get_item(_path(request), item_id)


@internal.post("/items/{item_id}/send-failed")
def send_failed(request: Request, item_id: int, body: DetailIn | None = None) -> dict[str, Any]:
    service.record_sent(_path(request), item_id, False, body.detail if body else None)
    return queries.get_item(_path(request), item_id)


# --- requests: what the human asked for, and what the runner did (docs/ask/DESIGN.md)


@internal.get("/requests")
def open_requests(
    request: Request,
    state: Literal["open", "stale"] = "open",
    older_than_seconds: Annotated[int, Query(ge=60, le=86400)] = 300,
) -> list[dict[str, Any]]:
    return queries.open_requests(_path(request), older_than_seconds if state == "stale" else None)


@internal.post("/requests/{item_id}/results")
def request_result(request: Request, item_id: int, body: ResultIn) -> dict[str, Any]:
    try:
        applied = service.deliver_result(
            _path(request),
            item_id,
            body.expected_state,
            body.outcome,
            body.text,
            [a.model_dump() for a in body.actions],
        )
    except service.Invalid as exc:
        raise HTTPException(422, str(exc)) from None
    item = queries.get_item(_path(request), item_id)
    return {"applied": applied != "", "texts": applied, "item": item}


# --- 澪 (Muse): what SAYORI asks of her, and her answers (docs/muse/DESIGN.md)


@internal.post("/muse/jobs", status_code=201)
def create_job(request: Request, body: JobIn) -> dict[str, Any]:
    try:
        return jobs.create(
            _path(request),
            request.app.state.clock(),
            body.kind,
            body.request,
            body.ttl_seconds,
            body.item_id,
        )
    except jobs.TooLarge:
        raise HTTPException(413, "request too large") from None


@internal.get("/muse/jobs/{ref}")
def get_job(request: Request, ref: str) -> dict[str, Any]:
    return jobs.get(_path(request), request.app.state.clock(), ref)


@muse.post("/jobs/take")
def take_jobs(request: Request) -> list[dict[str, Any]]:
    return jobs.take(_path(request), request.app.state.clock())


@muse.post("/jobs/{ref}/answer", status_code=204)
def answer_job(request: Request, ref: str, body: AnswerIn) -> Response:
    jobs.answer(_path(request), request.app.state.clock(), ref, body.answer)
    return Response(status_code=204)


@muse.post("/items")
def muse_create_item(request: Request, body: MuseItemIn, response: Response) -> dict[str, Any]:
    if (body.kind == "approval") != (body.draft is not None):
        raise HTTPException(422, "draft is required for approval items only")
    day_ago = (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="microseconds")
    if queries.count_recent(_path(request), "muse", day_ago) >= MUSE_ITEMS_PER_DAY:
        raise HTTPException(429, "too many items today")
    data = body.model_dump() | {"source": "muse", "actor": "sayori"}
    if body.dedupe_key is not None:
        data["dedupe_key"] = "muse:" + body.dedupe_key
    item_id, created = service.create_item(_path(request), data)
    response.status_code = 201 if created else 200
    item = queries.get_item(_path(request), item_id)
    return {"id": item["id"], "kind": item["kind"], "state": item["state"], "created": created}


@muse.get("/items")
def muse_list_items(request: Request) -> dict[str, Any]:
    return queries.muse_list(_path(request))


@muse.get("/items/{item_id}")
def muse_get_item(request: Request, item_id: int) -> dict[str, Any]:
    return queries.muse_item(_path(request), item_id)


# 澪 asks on the human's behalf: a request like any other, told apart only by its source.
# She reads and writes on only her own requests; GO, close and undo stay with the browser.
# Off unless `SAYORI_MUSE_REQUESTS=true`. Checked here, after the key gate (auth.py): a caller
# without the key gets 401 either way and cannot learn whether the switch is on. Off answers
# like an item that is not there, before the body is read, so nothing is made or changed.


def _muse_requests_on(request: Request) -> None:
    if not request.app.state.settings.muse_requests:
        raise service.NotFound


_ASKING = [Depends(_muse_requests_on)]


@muse.post("/requests", status_code=201, dependencies=_ASKING)
def muse_create_request(request: Request, body: RequestIn) -> dict[str, Any]:
    day_ago = (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="microseconds")
    try:
        item_id = service.create_request(
            _path(request), body.text, "muse", (MUSE_REQUESTS_PER_DAY, day_ago)
        )
    except service.TooMany:
        raise HTTPException(429, "too many requests today") from None
    return queries.muse_request(_path(request), item_id)


@muse.get("/requests/{item_id}", dependencies=_ASKING)
def muse_get_request(request: Request, item_id: int) -> dict[str, Any]:
    return queries.muse_request(_path(request), item_id)


@muse.post("/requests/{item_id}/followups", dependencies=_ASKING)
def muse_followup(request: Request, item_id: int, body: RequestIn) -> dict[str, Any]:
    service.add_followup(_path(request), item_id, body.text, source="muse")
    return queries.muse_request(_path(request), item_id)
