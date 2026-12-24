"""What a worker may do without asking (docs/worker/DESIGN.md, section 3.6)."""

import re
from collections.abc import Collection
from pathlib import Path
from typing import Any, Literal

Decision = Literal["allow", "ask", "deny"]

READ_TOOLS = {"Read": "file_path", "Glob": "path", "Grep": "path"}
WRITE_TOOLS = {"Write": "file_path", "Edit": "file_path"}
QUESTION_TOOL = "AskUserQuestion"
# The tools a worker has at all.
TOOLS = (*READ_TOOLS, *WRITE_TOOLS, "Bash", QUESTION_TOOL)
READ_ONLY_GIT = ("git status", "git diff", "git log --oneline")


def _inside(value: Any, worktree: Path) -> Path | None:
    """The place `value` names, relative to the worktree, with links and `..` resolved."""
    if not isinstance(value, str) or not value or "\0" in value:
        return None
    if value != value.strip() or value.startswith("~"):
        return None  # the CLI trims and expands these, so it would go somewhere else
    root = worktree.resolve()
    try:
        place = (root / value).resolve()
    except (OSError, RuntimeError):
        return None
    return place.relative_to(root) if place.is_relative_to(root) else None


def decide(
    tool: str, tool_input: dict[str, Any], worktree: Path, test_commands: Collection[str]
) -> Decision:
    if tool in READ_TOOLS:
        value = tool_input.get(READ_TOOLS[tool])
        if value is None and tool != "Read":
            value = "."
        if tool == "Glob" and _escapes(tool_input.get("pattern")):
            return "ask"
        if tool == "Grep" and _escapes(tool_input.get("glob", "")):
            return "ask"
        return "allow" if _inside(value, worktree) is not None else "ask"
    if tool in WRITE_TOOLS:
        place = _inside(tool_input.get(WRITE_TOOLS[tool]), worktree)
        if place is None:
            return "ask"
        # git run by the program outside the sandbox reads this: never the worker's to write.
        return "deny" if not place.parts or ".git" in place.parts else "allow"
    if tool == "Bash":
        if tool_input.get("dangerouslyDisableSandbox") or tool_input.get("run_in_background"):
            return "ask"
        command = tool_input.get("command")
        return "allow" if command in READ_ONLY_GIT or command in test_commands else "ask"
    return "ask"


def pinned(tool: str, tool_input: dict[str, Any], worktree: Path) -> dict[str, Any]:
    """The input of an allowed file tool, with the place `decide` looked at as a full path.

    What the CLI makes of a path is then what was allowed.
    """
    key = (READ_TOOLS | WRITE_TOOLS)[tool]
    place = _inside(tool_input.get(key) or ".", worktree)
    assert place is not None
    return tool_input | {key: str(worktree.resolve() / place)}


def _escapes(pattern: Any) -> bool:
    """A pattern that can name something outside the folder it is applied to."""
    if not isinstance(pattern, str) or ".." in pattern or "\\" in pattern:
        return True
    # A full path or `~`, at the start or as one of several (`{/etc,a}/*`).
    return re.search(r"(^|[{,(|!\s])[/~]", pattern) is not None
