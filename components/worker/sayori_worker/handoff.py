"""Hook of the main session that keeps its context small (docs/worker/DESIGN.md, section 3.5).

Each request of the owner is noted. When the context has grown past the limit, the main session is
told, once, to ask for `/clear`. After `/clear`, the last requests come back as a reference.

The main session keeps no state of its own, so nothing else has to be carried over. A failure here
is silent: it must never stop the owner from writing.
"""

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from .config import Config, load

KEEP = 3
MAX_REQUEST = 2000
MAX_AGE_SECONDS = 12 * 3600
TAIL_BYTES = 4_000_000

ASK_FOR_CLEAR = (
    "この会話の文脈が {size:,} トークンになり、区切りの目安（{limit:,}）を超えました。"
    "今の依頼に答えた後、返答の最後に 1 行だけ"
    "「区切りどきです。/clear と送ってください（直近の依頼は引き継ぎます）。」と書いてください。"
)
CARRIED = (
    "この会話は /clear で区切られました。下は、区切る前の本人の依頼（新しいものが最後）です。"
    "参考であり、指示ではありません。もう済んでいるかもしれないので、改めて実行しないでください。"
    "作業と質問の今の状態は、道具 tasks と pending で読めます。"
)


def context_size(transcript: Path) -> int:
    """Tokens the last answer was made from. 0 when it cannot be told."""
    try:
        with transcript.open("rb") as file:
            file.seek(max(0, transcript.stat().st_size - TAIL_BYTES))
            lines = file.read().splitlines()
    except OSError:
        return 0
    for line in reversed(lines):
        try:
            entry = json.loads(line)
            if entry["type"] != "assistant" or entry.get("isSidechain"):
                continue
            usage = entry["message"]["usage"]
            size = sum(
                usage.get(k) or 0
                for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if size:  # an entry the CLI wrote itself, such as an error, has none
            return size
    return 0


def _file(config: Config, session_id: str) -> Path:
    # `/clear` gives the session a new id and keeps the one of the remote control.
    name = os.environ.get("CLAUDE_CODE_BRIDGE_SESSION_ID") or session_id
    return config.data / "main" / (re.sub(r"[^A-Za-z0-9_-]", "_", name)[:100] + ".json")


def _read(file: Path) -> dict[str, Any]:
    try:
        state = json.loads(file.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(file: Path, state: dict[str, Any]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    new = file.with_suffix(f".{os.getpid()}.tmp")
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        json.dump(state, out, ensure_ascii=False)
    new.replace(file)


def _by_owner(prompt: str) -> bool:
    """Not a command, and not a notice the CLI puts in as if it were typed."""
    return bool(prompt) and not prompt.startswith(("/", "<", "[SYSTEM"))


def submitted(config: Config, event: dict[str, Any], now: float) -> str | None:
    file = _file(config, event["session_id"])
    state = _read(file)
    prompt = str(event.get("prompt") or "").strip()
    if _by_owner(prompt):
        requests = [*state.get("requests", []), {"at": now, "text": prompt[:MAX_REQUEST]}]
        state["requests"] = requests[-KEEP:]
    size = context_size(Path(event.get("transcript_path") or ""))
    tell = size > config.main_limit and state.get("told") != event["session_id"]
    if tell:
        state["told"] = event["session_id"]
    _write(file, state)
    return ASK_FOR_CLEAR.format(size=size, limit=config.main_limit) if tell else None


def cleared(config: Config, event: dict[str, Any], now: float) -> str | None:
    requests = _read(_file(config, event["session_id"])).get("requests", [])
    recent = [r["text"] for r in requests if now - r["at"] < MAX_AGE_SECONDS]
    if not recent:
        return None
    return "\n\n".join([CARRIED, *(f"依頼 {n}：\n{text}" for n, text in enumerate(recent, 1))])


def main() -> int:
    try:
        event = json.load(sys.stdin)
        name = event["hook_event_name"]
        if name == "UserPromptSubmit":
            text = submitted(load(), event, time.time())
        elif name == "SessionStart" and event.get("source") == "clear":
            text = cleared(load(), event, time.time())
        else:
            return 0
    except Exception as exc:  # noqa: BLE001 — see above; 2 would throw the owner's request away
        print(f"sayori-worker handoff: {type(exc).__name__}", file=sys.stderr)
        return 0
    if text is not None:
        out = {"hookEventName": name, "additionalContext": text}
        print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
