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
