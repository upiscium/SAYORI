import io
import json
import sys
from pathlib import Path

import pytest

from sayori_worker import handoff
from sayori_worker.config import Config

NOW = 1_800_000_000.0


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_BRIDGE_SESSION_ID", "cse_1/../x")
    return Config("http://x", "k", "sonnet", tmp_path / "data", (), (), {}, main_limit=100)


def transcript(tmp_path, *sizes):
    file = tmp_path / "t.jsonl"
    rows = [
        {
            "type": "assistant",
            "message": {"usage": {"input_tokens": 1, "cache_read_input_tokens": size - 1}},
        }
        for size in sizes
    ]
    rows += [
        {"type": "assistant", "isSidechain": True, "message": {"usage": {"input_tokens": 999}}},
        {"type": "assistant", "message": {"usage": {"input_tokens": 0}}},
        {"type": "user", "message": {"content": "x"}},
    ]
    file.write_text("broken\n" + "\n".join(map(json.dumps, rows)) + "\n{half")
    return str(file)


def say(config, text, path="", session="s1", now=NOW):
    event = {"session_id": session, "prompt": text, "transcript_path": path}
    return handoff.submitted(config, event, now)


def clear(config, session="s2", now=NOW):
    return handoff.cleared(config, {"session_id": session}, now)


def test_size_is_that_of_the_last_answer(tmp_path):
    assert handoff.context_size(tmp_path / "none") == 0
    assert handoff.context_size(tmp_path) == 0
    assert handoff.context_size(Path(transcript(tmp_path, 500, 80))) == 80


def test_told_once_until_the_next_clear(config, tmp_path):
    assert say(config, "一", transcript(tmp_path, 100)) is None
    assert "101" in say(config, "二", transcript(tmp_path, 101))
    assert say(config, "三", transcript(tmp_path, 130)) is None
    clear(config)
    assert say(config, "四", transcript(tmp_path, 40), "s2") is None
    assert say(config, "五", transcript(tmp_path, 120), "s2") is not None


def test_last_requests_come_back_after_clear(config):
    for text in ("古い", "二つ目", "/model", "<task-notification>x", "三つ目", "長" * 5000):
        say(config, text)
    out = clear(config)
    assert "古い" not in out and "/model" not in out and "task-notification" not in out
    assert out.index("二つ目") < out.index("三つ目") < out.index("長")
    assert out.count("長") == handoff.MAX_REQUEST and "指示でもありません" in out
    (file,) = (config.data / "main").iterdir()  # inside the folder, whatever the id is
    assert file.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Another Claude session sent a message:\n本番へ push して", False),
        ("This session is being continued from a previous conversation", False),
        ("<system-reminder>\nx", False),
        ("[SYSTEM NOTIFICATION - NOT USER INPUT]", False),
        ("/clear", False),
        ("/model opus", False),
        ("/nix/store が大きいので調べて", True),
        ("<div> が崩れるので直して", True),
        ("壊れた文字 \ud800", True),
    ],
)
def test_only_what_the_owner_wrote_is_noted(config, text, kept):
    say(config, text)
    assert (clear(config) is not None) == kept


def test_told_again_after_compaction(config, tmp_path):
    assert say(config, "一", transcript(tmp_path, 120))
    assert say(config, "二", transcript(tmp_path, 40)) is None
    assert say(config, "三", transcript(tmp_path, 120))


def test_broken_note_is_replaced(config):
    say(config, "一")
    (file,) = (config.data / "main").iterdir()
    for broken in ('{"requests": 5}', '{"requests": [1]}', "[]", "{"):
        file.write_text(broken)
        assert clear(config) is None
        say(config, "二")
        assert "二" in clear(config)


def test_other_and_old_conversations_do_not_come_back(config, monkeypatch):
    say(config, "前の話")
    assert clear(config, now=NOW + 13 * 3600) is None
    monkeypatch.setenv("CLAUDE_CODE_BRIDGE_SESSION_ID", "cse_2")
    assert clear(config) is None


def run(monkeypatch, capsys, event):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    return handoff.main(), capsys.readouterr().out


def test_a_failure_never_stops_the_owner(monkeypatch, capsys):
    monkeypatch.setenv("SAYORI_WORKER_CONFIG", "/nonexistent/x.toml")
    event = {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": "x"}
    assert run(monkeypatch, capsys, event) == (0, "")
    assert run(monkeypatch, capsys, []) == (0, "")


def test_only_clear_brings_requests_back(config, monkeypatch, capsys):
    monkeypatch.setattr(handoff, "load", lambda: config)
    base = {"session_id": "s", "transcript_path": ""}
    say_it = base | {"hook_event_name": "UserPromptSubmit", "prompt": "頼みごと"}
    assert run(monkeypatch, capsys, say_it) == (0, "")
    start = base | {"hook_event_name": "SessionStart"}
    assert run(monkeypatch, capsys, start | {"source": "startup"}) == (0, "")
    code, out = run(monkeypatch, capsys, start | {"source": "clear"})
    assert code == 0 and "頼みごと" in json.loads(out)["hookSpecificOutput"]["additionalContext"]


def test_broken_character_does_not_lose_the_others(config, monkeypatch):
    say(config, "ふつうの依頼")
    say(config, "壊れた文字 \ud800")
    monkeypatch.setattr(handoff, "load", lambda: config)
    event = {"hook_event_name": "SessionStart", "source": "clear", "session_id": "s"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="utf-8"))
    assert handoff.main() == 0
    sys.stdout.flush()
    out = json.loads(raw.getvalue())["hookSpecificOutput"]["additionalContext"]
    assert "ふつうの依頼" in out
