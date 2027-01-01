"""HTTP routes of the hosts' reports (docs/waiting/DESIGN.md)."""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import hosts
from .api import _path

Word = Annotated[str, StringConstraints(max_length=100)]


class _In(BaseModel):
    # The hosts are updated apart from this program: a value it does not know is left out.
    model_config = ConfigDict(extra="ignore")


class SessionIn(_In):
    id: str = Field(pattern=r"^[A-Za-z0-9-]{1,100}$")
    name: str | None = Field(default=None, max_length=200)
    folder: str | None = Field(default=None, max_length=200)
    remote_id: Word | None = None
    status: Word | None = None
    waiting_for: Word | None = None
    state: Word | None = None


class StateIn(_In):
    name: str = Field(min_length=1, max_length=250)
    text: str = Field(max_length=30_000)


class ReportIn(_In):
    """`sessions` is null when the host could not read its own list."""

    sessions: list[SessionIn] | None = Field(max_length=200)
    # Some entries of the list could not be read, and are not in `sessions`.
    partial: bool = False
    # The state files of the host that wait for the owner. Not said in every report; null when
    # the host could not read them.
    states: list[StateIn] | None = Field(default=None, max_length=100)
    states_partial: bool = False


class ToldSession(_In):
    host: Word
    id: Word
    since: Word


class ToldIn(_In):
    sessions: list[ToldSession] = Field(default_factory=list, max_length=1000)
    hosts: list[Word] = Field(default_factory=list, max_length=100)


class AwayIn(_In):
    since: Word


class NameIn(_In):
    name: str = Field(max_length=hosts.NAME_MAX)


browser = APIRouter(prefix="/api/hosts")
internal = APIRouter(prefix="/internal/hosts")
host = APIRouter(prefix="/hosts")


def _view(request: Request) -> dict[str, Any]:
    state = request.app.state
    return hosts.view(
        _path(request), state.clock(), list(state.settings.host_tokens), state.started_at
    )


@host.post("/report")
def report(request: Request, body: ReportIn) -> dict[str, Any]:
    """Which host this is comes from the key (set by the gate), never from what it says."""
    sessions = None if body.sessions is None else [s.model_dump() for s in body.sessions]
    path, now, host = _path(request), request.app.state.clock(), request.state.host
    if "states" in body.model_fields_set:
        states = None if body.states is None else {s.name: s.text for s in body.states}
        hosts.put_states(path, now, host, states, body.states_partial)
    return hosts.report(path, now, host, sessions, body.partial)


@browser.get("/waiting")
def browser_waiting(request: Request) -> dict[str, Any]:
    return hosts.screen(_path(request), request.app.state.clock(), _view(request))


def _known_host(request: Request, host: str) -> str:
    if host not in request.app.state.settings.host_tokens:
        raise HTTPException(404, "no such host")
    return host


@browser.post("/{host}/sessions/{session_id}/archive", status_code=204)
def put_away(request: Request, host: str, session_id: str, body: AwayIn) -> None:
    now = request.app.state.clock()
    if not hosts.put_away(_path(request), now, _known_host(request, host), session_id, body.since):
        raise HTTPException(409, "the session has not ended, or went on since")


@browser.delete("/{host}/sessions/{session_id}/archive", status_code=204)
def take_back(request: Request, host: str, session_id: str) -> None:
    hosts.take_back(_path(request), _known_host(request, host), session_id)


@browser.put("/{host}/sessions/{session_id}/name", status_code=204)
def give_name(request: Request, host: str, session_id: str, body: NameIn) -> None:
    if not hosts.give_name(_path(request), _known_host(request, host), session_id, body.name):
        raise HTTPException(404, "no such session")


@internal.get("/waiting")
def internal_waiting(request: Request) -> dict[str, Any]:
    return _view(request)


@internal.get("/states")
def states(request: Request) -> dict[str, Any]:
    """For the runner only: the texts are not shown in the browser."""
    state = request.app.state
    return {"hosts": hosts.states(_path(request), list(state.settings.host_tokens))}


@internal.post("/told")
def told(request: Request, body: ToldIn) -> dict[str, bool]:
    hosts.told(
        _path(request),
        request.app.state.clock(),
        [s.model_dump() for s in body.sessions],
        body.hosts,
    )
    return {"ok": True}
