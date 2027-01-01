"""Settings, from a TOML file outside every worktree."""

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CONFIG_ENV = "SAYORI_WORKER_CONFIG"
DEFAULT_CONFIG = "~/.config/sayori/worker.toml"
# Never readable by a sandboxed command. The settings folder holds the key to the inbox.
# What a sandboxed command cannot read: where people and other programs keep their files (/var has
# the journal and the core dumps, which the owner's account can read). What a
# task needs from there is opened one by one, so a new kind of secret is hidden without a change.
DENY_READ = ("~", "/tmp", "/var", "/run/user", "/etc/sayori", "/mnt", "/media", "/srv")
TALK_MODELS = ("sonnet", "opus", "haiku")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Project:
    name: str
    repo: Path
    base: str
    setup: tuple[str, ...]
    tests: dict[str, str]
    github: str | None = None  # owner/repo, where a Draft PR may go after the owner's GO


@dataclass(frozen=True)
class Onward:
    """How far a worker goes on by itself once it has answered (`onward`)."""

    times: int = 2
    minutes: int = 60  # its workers ran, all together
    used: float = 0.8  # of the plan of five hours


@dataclass(frozen=True)
class Config:
    inbox_url: str
    inbox_token: str
    model: str
    data: Path
    deny_read: tuple[Path, ...]
    launcher: tuple[str, ...]
    projects: dict[str, Project]
    claude: str = "claude"  # for the design sessions
    main_limit: int = 120_000  # tokens of context, after which the main session asks for /clear
    talk_model: str | None = None  # of the talk role, unless the owner chooses. None: it is off
    talk_tasks: tuple[str, ...] = ()  # the command for the owner's tasks (`sayori_runner tasks`)
    # What goes before the command that starts a design session. None: the talk role starts none.
    talk_design: tuple[str, ...] | None = None
    # What must not go to GitHub unseen (names of hosts and so on). None:「Draft PRまで」is off.
    hidden: tuple[str, ...] | None = None
    onward: Onward | None = None  # None: a worker ends with its first answer
    allow_read: tuple[Path, ...] = ()  # opened again inside what is denied
    path: Path = Path(DEFAULT_CONFIG)  # the file this came from

    def worktree(self, task_id: int) -> Path:
        return self.data / "worktrees" / str(task_id)

    def task_dir(self, task_id: int) -> Path:
        """What the program keeps about a task: the lock, the test script, the temp folder."""
        return self.data / "tasks" / str(task_id)

    def project(self, name: str) -> Project:
        if name not in self.projects:
            raise ConfigError(f"unknown project: {name}")
        return self.projects[name]


def _path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _repository(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", value):
        raise ValueError("github must be owner/repo")
    return value


def _talk_model(talk: dict[str, Any] | None) -> str | None:
    if talk is None:
        return None
    model = talk.get("model", "sonnet")
    if model not in TALK_MODELS:
        raise ValueError("talk.model")
    return model


def _design(value: list[str] | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(part, str) for part in value):
        raise ValueError("talk.design")
    return tuple(value)


def _hidden(ahead: Any) -> tuple[str, ...] | None:
    if ahead is None:
        return None
    hidden = ahead.get("hidden")
    # Without a word the check knows nothing of this owner's own places: that is not a yes.
    if not isinstance(hidden, list) or not hidden:
        raise ConfigError("[ahead] needs hidden, a list of words")
    if any(not isinstance(w, str) or not w.strip() for w in hidden):
        raise ConfigError("hidden takes words")
    return tuple(w.strip() for w in hidden)


def _onward(given: Any) -> Onward | None:
    if given is None:
        return None
    if not isinstance(given, dict) or not {*given} <= {"times", "minutes", "used"}:
        raise ConfigError("[onward] takes times, minutes and used")
    out = Onward(**given)
    whole = all(isinstance(n, int) and not isinstance(n, bool) for n in (out.times, out.minutes))
    if not whole or not (0 <= out.times <= 10 and out.minutes > 0):
        raise ConfigError("[onward] times is 0 to 10, minutes more than 0")
    if isinstance(out.used, bool) or not isinstance(out.used, int | float) or not 0 < out.used <= 1:
        raise ConfigError("[onward] used is a part of 1")
    return out


def load(path: str | None = None) -> Config:
    file = _path(path or os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG)
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
        inbox = raw["inbox"]
        data = _path(raw.get("data", "~/.local/share/sayori-worker"))
        if data.is_relative_to(file.parent):
            # The settings folder cannot be read by a worker, so its worktree cannot be there.
            raise ConfigError("data must be outside the folder of the settings")
        projects = {
            name: Project(
                name=name,
                repo=_path(p["repo"]),
                base=p.get("base", "main"),
                setup=tuple(p.get("setup", ())),
                tests=dict(p.get("tests", {})),
                github=_repository(p.get("github")),
            )
            for name, p in raw.get("projects", {}).items()
        }
        return Config(
            inbox_url=inbox["url"].rstrip("/"),
            inbox_token=_path(inbox["token_file"]).read_text(encoding="utf-8").strip(),
            model=raw.get("model", "sonnet"),
            data=data,
            deny_read=tuple(
                _path(p) for p in (*DENY_READ, str(file.parent), *raw.get("deny_read", ()))
            ),
            allow_read=tuple(_path(p) for p in raw.get("allow_read", ())),
            launcher=tuple(raw.get("launcher", ())),
            projects=projects,
            main_limit=int(raw.get("main_limit", 120_000)),
            claude=raw.get("claude", "claude"),
            talk_model=_talk_model(raw.get("talk")),
            talk_tasks=tuple(raw.get("talk", {}).get("tasks", ())),
            talk_design=_design(raw.get("talk", {}).get("design")),
            hidden=_hidden(raw.get("ahead")),
            onward=_onward(raw.get("onward")),
            path=file,
        )
    except (
        OSError,
        tomllib.TOMLDecodeError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        # The message names the kind of error only: the file holds paths and points at the key.
        raise ConfigError(f"cannot read the settings: {type(exc).__name__}") from None
