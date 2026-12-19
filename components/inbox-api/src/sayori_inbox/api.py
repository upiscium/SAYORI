"""HTTP routes."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from . import jobs, queries, service

Kind = Literal["notice", "approval"]
Source = Literal["gmail", "github", "slack", "discord", "sayori", "manual", "muse"]
State = Literal[
    "unread", "read", "awaiting_go", "revising", "go_given", "sent", "send_failed", "closed"
]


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


MUSE_ITEMS_PER_DAY = 50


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
    kind: Kind | None = None,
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
