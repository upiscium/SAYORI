"""The notes of the talk, one for each topic (docs/talk/DESIGN.md, section 5.1)."""

import pytest
from test_talk import decide, finish, say, start, take


@pytest.fixture
def turn(client):
    """Everything the owner says, and what is done in the answer to it."""

    class Turn:
        n = 0

        def __init__(self, text):
            Turn.n += 1
            say(client, text, Turn.n)
            take(client)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            finish(client, start(client))

        def write(self, name, now="途中", next="続ける", expect=200, **more):
            body = {"name": name, "now": now, "next": next} | more
            r = client.post("/internal/talk/topic", json=body)
            assert r.status_code == expect, r.text
            return r.json()

        def back(self, name, expect=200):
            r = client.post("/internal/talk/topic/back", json={"name": name})
            assert r.status_code == expect, r.text
            return r.json()

    Turn.n = 0
    return Turn


def read(client, name, expect=200):
    r = client.get("/internal/talk/topic", params={"name": name})
    assert r.status_code == expect, r.text
    return r.json()


def told(client):
    return client.get("/internal/talk/handover").json()["topics"]


def names(client):
    return [n["name"] for n in told(client)["open"]]


def test_a_note_goes_on_from_the_one_before(client, turn, clock):
    assert told(client) == {"open": [], "more": 0, "names": []}
    with turn("釣りの記録を付ける道具を作りたい") as t:
        first = t.write("釣りの記録", "作ると決めた", "本人が項目を決める")
        assert (first["written"], first["new"], first["others"]) == (True, True, [])
    clock.advance(60)
    with turn("項目は場所と魚だけにする") as t:
        decide(client, "項目は場所と魚", "場所と魚だけ")
        t.write("釣りの記録", "項目は場所と魚", "画面を作る", seen=first["seen"])
    note = read(client, "釣りの記録")
    assert (note["now"], note["next"], note["created_at"]) == (
        "項目は場所と魚",
        "画面を作る",
        clock.now,
    )
    # What the owner said comes from the record, not from the note.
    assert [m["text"] for m in note["said"]] == [
        "釣りの記録を付ける道具を作りたい",
        "項目は場所と魚だけにする",
    ]
    assert note["decided"] == [{"text": "項目は場所と魚", "quote": "場所と魚だけ"}]
    assert [(n["name"], n["next"]) for n in told(client)["open"]] == [("釣りの記録", "画面を作る")]


def test_a_note_that_was_not_read_is_not_written_over(client, turn):
    with turn("釣り") as t:
        seen = t.write("釣りの記録", "大事な中身")["seen"]
    with turn("釣りの続き") as t:
        for given in ({}, {"seen": seen + 5}):
            out = t.write("釣りの記録", "短い中身", **given)
            assert out["written"] is False
            assert (out["note"]["now"], out["note"]["seen"]) == ("大事な中身", seen)
        assert t.write("釣りの記録", "合わせた中身", seen=seen)["written"] is True
    assert read(client, "釣りの記録")["now"] == "合わせた中身"


def test_names_that_look_the_same_are_one_topic(client, turn):
    with turn("a") as t:
        seen = t.write("SAYORI の画面")["seen"]
        assert t.write("ｓａｙｏｒｉの画面")["written"] is False
        assert t.write("sayoriの画面", seen=seen)["name"] == "SAYORI の画面"
    assert names(client) == ["SAYORI の画面"]


def test_a_note_under_the_wrong_topic_is_taken_back(client, turn):
    with turn("釣り") as t:
        seen = t.write("釣り", "正しい中身")["seen"]
    with turn("旅行の宿を決めた") as t:
        t.write("釣り", "宿を決めた", seen=seen)
        decide(client, "宿を決めた", "宿を決めた")
    with turn("それは旅行の話") as t:
        out = t.back("釣り")
        assert (out["dropped"]["now"], out["note"]["now"]) == ("宿を決めた", "正しい中身")
        new = t.write("旅行", "宿を決めた")
        assert new["others"] == ["釣り"]
        assert t.write("釣り", "x", seen=out["dropped"]["seen"])["written"] is False
    note = read(client, "釣り")
    assert (note["now"], note["decided"], len(note["said"])) == ("正しい中身", [], 1)
    with turn("旅行も違う") as t:
        assert t.back("旅行")["note"] is None  # it was the only one: the topic is gone
        t.back("旅行", expect=404)
    read(client, "旅行", expect=404)
    assert names(client) == ["釣り"]


def test_what_one_turn_wrote_twice_is_taken_back_together(client, turn):
    with turn("釣り") as t:
        seen = t.write("釣り", "前の中身")["seen"]
    with turn("場所と、魚も") as t:  # the answer was stopped for what was added, and begun anew
        seen = t.write("釣り", "場所", seen=seen)["seen"]
        t.write("釣り", "場所と魚", seen=seen)
    assert len(read(client, "釣り")["said"]) == 2
    with turn("それは釣りの話ではない") as t:
        assert t.back("釣り")["note"]["now"] == "前の中身"


def test_a_topic_with_nothing_left_is_not_told_of_and_can_go_on(client, turn):
    with turn("釣り") as t:
        seen = t.write("釣り")["seen"]
        seen = t.write("釣り", "できあがった", "", seen=seen)["seen"]
    assert names(client) == []
    assert [n["name"] for n in client.get("/internal/talk/topics").json()] == ["釣り"]
    with turn("釣りの続き") as t:
        assert t.write("釣り", "直す")["written"] is False
        t.write("釣り", "直す", "色を変える", seen=seen)
    assert names(client) == ["釣り"]


def test_the_newest_topics_are_told_and_the_rest_counted(client, turn):
    with turn("a") as t:
        made = [t.write(f"話題 {n}") for n in range(12)]
        assert [m["changed"] for m in made] == [True] * 12
        last = t.write("話題 0", seen=made[0]["seen"])
        assert (last["new"], last["changed"]) == (False, True)
        assert t.write("話題 0", seen=last["seen"])["changed"] is False
    assert names(client) == ["話題 0", *(f"話題 {n}" for n in range(11, 2, -1))]
    assert told(client)["more"] == 2


def test_only_in_an_answer(client, turn):
    with turn("a") as t:
        pass
    t.write("釣り", expect=409)
    t.back("釣り", expect=409)


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "あ" * 41},
        {"name": "二\n行"},
        {"name": " "},
        {"now": "あ" * 501},
        {"now": " "},
        {"next": "あ" * 151},
        {"now": "鍵は ghp_abcdefghijklmnop"},
        {"now": "sk-abc-defghijk"},
        {"now": "鍵はghp_abcdefghijklmnop"},
        {"next": "-----BEGIN OPENSSH PRIVATE KEY-----"},
    ],
)
def test_what_does_not_belong_in_a_note(client, turn, bad):
    with turn("a") as t:
        t.write(**({"name": "釣り", "now": "途中", "next": "続ける"} | bad), expect=422)
    assert told(client)["open"] == []


def test_long_words_of_the_owner_are_cut(client, turn):
    with turn("あ" * 301) as t:
        t.write("釣り")
    ((said,),) = [read(client, "釣り")["said"]]
    assert (len(said["text"]), said["cut"]) == (300, 1)
