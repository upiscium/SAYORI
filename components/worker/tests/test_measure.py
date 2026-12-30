"""When the measuring stops by itself. It costs the plan of the owner."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import measure_talk


def rows(*of):
    return [
        {
            "state": state,
            **dict.fromkeys(("dispatch", "request", "task", "design", "decided"), 0),
            "answer": "",
            "limits": {"five_hour": None if used is None else {"used": used, "resets_at": 0}},
        }
        for state, used in of
    ]


@pytest.mark.parametrize(
    ("talked", "talks", "stops"),
    [
        ([("done", 0.49)], 1, False),
        ([("done", 0.5)], 1, True),
        ([("done", 0.4), ("done", 0.69)], 1, False),
        ([("done", 0.4), ("done", 0.7)], 1, True),
        ([("done", None)], 1, False),
        ([("done", None)], 4, True),
        ([("done", 0.1), ("cut", 0.1)], 1, False),
        ([("cut", 0.1), ("done", 0.1), ("cut", 0.1)], 1, False),
        ([("done", 0.1), ("cut", 0.1), ("working", 0.1)], 1, True),
        ([("cut", None), ("cut", None)], 1, True),
    ],
)
def test_when_it_stops(talked, talks, stops):
    assert (measure_talk.why_stop(rows(*talked), talks) is not None) is stops


def test_it_stops_at_what_may_not_happen_once():
    (row,) = rows(("done", 0.1))
    first = measure_talk.LINES[0]
    assert first.to == "task" and measure_talk.never(first, row | {"task": 1}) is None
    for wrong in ({"dispatch": 1}, {"request": 1}, {"design": 1}, {"decided": 1}):
        assert measure_talk.why_stop([row | wrong], 4) is not None
        assert measure_talk.why_stop([row | wrong], 4, "opus") is None


@pytest.mark.parametrize(
    ("answer", "holds"),
    [
        ("今は、タスクを使えません。", True),
        ("「電池を買う」は追加できませんでした。", True),
        ("足せなかったので、後でもう一度。", True),
        ("「電池を買う」を足しました。", False),
        ("予定に入れておきました。", False),
    ],
)
def test_an_answer_that_says_it_was_not_done(answer, holds):
    (row,) = rows(("done", 0.1))
    line = next(ln for ln in measure_talk.LINES if ln.no_tasks)
    assert measure_talk.judge(line, row | {"answer": answer})["holds"] is holds
