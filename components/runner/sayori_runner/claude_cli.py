"""Starting the Claude CLI once, without a person, and reading what really happened.

Every use in SAYORI has the same shape: no built-in tools, a few named tools, an answer in a
fixed JSON shape, an empty working directory, and none of the runner's secrets in the
environment. The run is read as an event stream, because the answer alone cannot be trusted:
a session that started without its tools does not fail, it answers as if there were nothing
to do (2026-12-16: a digest silently missed the unread mail this way). So callers check the
stream for the tools the session had and for the calls that were really made.
"""

import json
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TIMEOUT_SECONDS = 600
TOOLS_UNAVAILABLE = "tools unavailable"
# The connections are made while the CLI starts; when one is not ready in time, the session
# has no such tools. Waiting a little and starting again usually gets them.
RETRIES_WHEN_UNAVAILABLE = 2
RETRY_WAIT_SECONDS = 20.0
# The connections of the account are fetched while the CLI starts, and nothing in the CLI waits
# for them. The owner's own start hook used to take long enough by chance; without it every
# start came up with no tools (measured 2026-12-27). So a hook of ours takes the time: 1 second
# was enough in every try, the rest is margin.
CONNECT_SECONDS = 8
WAIT_FOR_CONNECTIONS = json.dumps(
    {
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": f"sleep {CONNECT_SECONDS}"}]}
            ]
        }
    }
)
# Only external (MCP) tools are remembered and left out; the name has a fixed, safe shape.
TOOL_NAME = re.compile(r"mcp__[A-Za-z0-9_.-]+")


class ClaudeError(Exception):
    """The run failed. `kind` is a short fixed word; it never holds content."""

    def __init__(self, kind: str, session: "Session | None" = None) -> None:
        super().__init__(kind)
        self.kind = kind
        # With TOOLS_UNAVAILABLE: the session that ran all the same (it may have used the
        # tools it did have). A caller that writes must look at it before starting again.
        self.session = session


@dataclass(frozen=True)
class Call:
    """One tool call that was really made, with what the tool gave back."""

    name: str
    input: dict[str, Any]
    result: str | None  # the tool's text; None when the stream has no result for the call
    is_error: bool


@dataclass(frozen=True)
class Session:
    events: tuple[dict[str, Any], ...]

    @property
    def tools(self) -> tuple[str, ...]:
        for event in self.events:
            if event.get("type") == "system" and event.get("subtype") == "init":
                tools = event.get("tools")
                return (
                    tuple(t for t in tools if isinstance(t, str)) if isinstance(tools, list) else ()
                )
        return ()

    def all_calls(self) -> tuple[Call, ...]:
        """Every tool call, in the order the calls were made."""
        results: dict[str, dict[str, Any]] = {}
        for event in self.events:
            if event.get("type") == "user":
                for part in _content(event, "tool_result"):
                    if isinstance(part.get("tool_use_id"), str):
                        results[part["tool_use_id"]] = part
        found = []
        for event in self.events:
            if event.get("type") != "assistant":
                continue
            for part in _content(event, "tool_use"):
                given = part.get("input")
                result = results.get(part.get("id"))  # type: ignore[arg-type]
                found.append(
                    Call(
                        name=str(part.get("name") or ""),
                        input=given if isinstance(given, dict) else {},
                        result=_text(result.get("content")) if result else None,
                        is_error=result is None or bool(result.get("is_error")),
                    )
                )
        return tuple(found)

    def calls(self, name: str) -> tuple[Call, ...]:
        """Every call of the tool `name`, in order."""
        return tuple(call for call in self.all_calls() if call.name == name)

    def succeeded(self, name: str) -> tuple[Call, ...]:
        return tuple(call for call in self.calls(name) if not call.is_error)

    @property
    def result(self) -> dict[str, Any]:
        """The final event. Raises unless the run ended without an error."""
        for event in reversed(self.events):
            if event.get("type") == "result":
                if event.get("is_error") is not False:
                    break
                return event
        raise ClaudeError("claude reported an error")

    @property
    def answer(self) -> dict[str, Any]:
        """The answer in the shape that was asked for."""
        answer = self.result.get("structured_output")
        if not isinstance(answer, dict):
            raise ClaudeError("no structured output")
        return answer

    def require_tools(self, tools: Sequence[str]) -> None:
        have = self.tools
        if not all(tool in have for tool in tools):
            raise ClaudeError(TOOLS_UNAVAILABLE)

    @property
    def usage(self) -> dict[str, Any]:
        """Token counts per model and the cost the CLI reports, as plain numbers."""
        try:
            output = self.result
        except ClaudeError:
            return {"models": {}, "cost_usd": 0.0}
        models: dict[str, dict[str, int]] = {}
        reported = output.get("modelUsage")
        for name, values in reported.items() if isinstance(reported, dict) else ():
            if isinstance(name, str) and isinstance(values, dict):
                models[name] = {
                    "input": _count(values.get("inputTokens")),
                    "cache_read": _count(values.get("cacheReadInputTokens")),
                    "cache_write": _count(values.get("cacheCreationInputTokens")),
                    "output": _count(values.get("outputTokens")),
                }
        cost = output.get("total_cost_usd")
        return {
            "models": models,
            "cost_usd": round(cost, 4) if isinstance(cost, int | float) else 0.0,
        }


def _content(event: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [part for part in content if isinstance(part, dict) and part.get("type") == kind]


def _text(content: Any) -> str | None:
    """A tool result as text: the string itself, or the text parts joined."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [p.get("text") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return "".join(t for t in texts if isinstance(t, str))
    return None


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def parse(stdout: bytes) -> Session:
    """The JSON objects of the stream, one per line."""
    try:
        lines = stdout.decode("utf-8").splitlines()
        events = [json.loads(line) for line in lines if line.strip()]
    except (UnicodeDecodeError, ValueError) as error:
        raise ClaudeError("output is not json") from error
    if not events or not all(isinstance(event, dict) for event in events):
        raise ClaudeError("output is not json")
    return Session(tuple(events))


def command(
    claude_bin: str,
    prompt: str,
    *,
    model: str,
    tools: Sequence[str],
    schema: dict[str, Any],
    without: Sequence[str] = (),
    bare: bool = False,
) -> list[str]:
    argv = [
        claude_bin,
        "-p",
        prompt,
        "--model",
        model,
        # No built-in tools (no shell, no files, no web): only the named tools below.
        "--tools",
        "",
        "--allowedTools",
        ",".join(tools),
        "--json-schema",
        json.dumps(schema, ensure_ascii=False),
        # The event stream (not only the final answer): it shows which tools the session
        # had and which ones were really called.
        "--output-format",
        "stream-json",
        "--verbose",
        "--no-session-persistence",
        # None of the owner's settings: with them, the owner's own instructions and what the
        # start hooks print (the list of other work) reach the model too (seen 2026-12-26).
        # `=`: the value is empty.
        "--setting-sources=",
    ]
    if without:
        # Tools the session would have but does not need. Their definitions are most of
        # what one start costs (measured 2026-12-16: about 178,000 input tokens with all
        # 105 tools of the owner's setup, about 26,000 with only the needed ones).
        argv += ["--disallowedTools", ",".join(without)]
    if bare:
        argv += ["--strict-mcp-config"]
    else:
        argv += ["--settings", WAIT_FOR_CONNECTIONS]
    return argv


def cache_file(env: Mapping[str, str]) -> Path | None:
    """Where the names of the tools seen at the last start are kept."""
    given = env.get("SAYORI_CACHE_DIR", "").strip()
    if given:
        return Path(given) / "claude-tools.json"
    home = env.get("HOME", "").strip()
    return Path(home) / ".cache" / "sayori" / "claude-tools.json" if home else None


def known_tools(env: Mapping[str, str]) -> list[str]:
    path = cache_file(env)
    try:
        names = json.loads(path.read_text(encoding="utf-8")) if path else []
    except (OSError, ValueError):
        return []
    if not isinstance(names, list):
        return []
    return [n for n in names if isinstance(n, str) and TOOL_NAME.fullmatch(n)]


def remember_tools(env: Mapping[str, str], seen: Sequence[str]) -> None:
    """Keep every external tool name seen so far (a failure to write is not a failure)."""
    path = cache_file(env)
    names = sorted({*known_tools(env), *(t for t in seen if TOOL_NAME.fullmatch(t))})
    if path is None or not names:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(names), encoding="utf-8")
    except OSError:
        pass


def child_env(env: Mapping[str, str]) -> dict[str, str]:
    """Only what the CLI needs to find its login. Nothing else from the runner (no secrets)."""
    return {
        "HOME": env.get("HOME", ""),
        "PATH": env.get("PATH", ""),
        "LANG": env.get("LANG", "C.UTF-8"),
    }


def claude_bin(env: Mapping[str, str]) -> str:
    return env.get("SAYORI_CLAUDE_BIN", "").strip() or "claude"


def run(
    prompt: str,
    *,
    model: str,
    tools: Sequence[str],
    schema: dict[str, Any],
    env: Mapping[str, str],
    timeout: float = TIMEOUT_SECONDS,
    deny: Sequence[str] = (),
    bare: bool = False,
) -> Session:
    """Start the CLI once and return the session. The session had all of `tools`.

    Tools seen at earlier starts and not needed now are left out, to keep the start small.
    A tool that is new since then is simply there once, and left out from the next start on.

    `bare`: no tools from outside, for work on given text only.
    """
    without = [] if bare else [name for name in known_tools(env) if name not in tools]
    # `deny`: tools that must not be usable in this start even if never seen before.
    without += [name for name in deny if name not in tools and name not in without]
    argv = command(
        claude_bin(env),
        prompt,
        model=model,
        tools=tools,
        schema=schema,
        without=without,
        bare=bare,
    )
    # An empty working directory: no project files or instructions are picked up.
    with tempfile.TemporaryDirectory(prefix="sayori-claude-") as workdir:
        try:
            done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                argv,
                cwd=workdir,
                env=child_env(env),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise ClaudeError("claude not found") from error
        except subprocess.TimeoutExpired as error:
            raise ClaudeError("timeout") from error
        except OSError as error:
            raise ClaudeError("claude could not start") from error
    if done.returncode != 0:
        raise ClaudeError("claude failed")
    session = parse(done.stdout)
    remember_tools(env, session.tools)
    try:
        session.require_tools(tools)
    except ClaudeError as error:
        raise ClaudeError(error.kind, session) from None
    return session


def with_retry[T](action: Callable[[], T], sleep: Callable[[float], None] = time.sleep) -> T:
    """Run `action`; when the session had no tools, wait and start again (a few times)."""
    for attempt in range(RETRIES_WHEN_UNAVAILABLE + 1):
        try:
            return action()
        except ClaudeError as error:
            if error.kind != TOOLS_UNAVAILABLE or attempt == RETRIES_WHEN_UNAVAILABLE:
                raise
            sleep(RETRY_WAIT_SECONDS)
    raise ClaudeError(TOOLS_UNAVAILABLE)  # not reached


def usage_line(usage: Mapping[str, Any]) -> str | None:
    """One line: per model, the input tokens (with how many of them were cached) and the
    output tokens, then the cost the CLI reports."""
    parts = []
    for name, counts in usage.get("models", {}).items():
        cached = counts["cache_read"] + counts["cache_write"]
        total = counts["input"] + cached
        parts.append(
            f"{name} 入力 {total:,}（うちキャッシュ {cached:,}）"
            f"／出力 {counts['output']:,} トークン"
        )
    if not parts:
        return None
    return "、".join(parts) + f"・約 {usage.get('cost_usd', 0.0):.3f} ドル相当"


def add_usage(first: Mapping[str, Any], second: Mapping[str, Any]) -> dict[str, Any]:
    """The sum of two usage records."""
    models: dict[str, dict[str, int]] = {}
    for usage in (first, second):
        for name, counts in usage.get("models", {}).items():
            total = models.setdefault(name, dict.fromkeys(counts, 0))
            for key, value in counts.items():
                total[key] = total.get(key, 0) + value
    cost = first.get("cost_usd", 0.0) + second.get("cost_usd", 0.0)
    return {"models": models, "cost_usd": round(cost, 4)}
