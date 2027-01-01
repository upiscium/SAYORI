"""What counts as「Draft PRまで」, and what the check before it goes out finds."""

import re
import time

import pytest

from sayori_worker import ahead, leaks, publish

LONG = "あ" * 700


@pytest.mark.parametrize(
    "text",
    [
        "READMEの誤字を直して。Draft PRまで。",
        "READMEの誤字を直してほしい．\nDraft PRまで進めてほしい．",
        "talk.pyの並びを直してDraft PRまで",
        "作業12と同じ形に直して。Draft PRまで",
        "押したら落ちるのを直して。Draft PRまで",
        "あと、READMEも直して。Draft PRまで",
        "この作業はDraft PRまで",
        "並びを直して、draft pr まで出しておいてください！",
        "並びを直して，ＤｒａｆｔＰＲまでお願いします．",
        "許可の画面の文を短くして。今回はDraft PRまで",
        "merge はしないで、Draft PRまで",
        "動作を確認して、Draft PRまで",
        "「古い順」を「新しい順」にして。Draft PRまでで大丈夫です",
        "Draft PRまで\n\n",
    ],
)
def test_said_plainly_at_the_end_it_counts(text):
    assert ahead.said([text]) == ahead.GO


@pytest.mark.parametrize(
    "text",
    [
        "並びを直して。Draft PRまで？",
        "Draft PRまで進めてよいか考えて",
        "Draft PRまでは進めないで",
        "Draft PRまで進めない",
        "Draft PRまでの流れを文書にして",
        "Draft PRまで書けば聞かない形にして",
        # Something follows: it may take the words back.
        "Draft PRまで。ただし出す前に見せて",
        "Draft PRまで。push しないで",
        "Draft PRまで。やっぱりやめて",
        "Draft PRまで。いや、手元のcommitまででいい",
        "Draft PRまで。出す時は聞いて",
        "Draft PRまで。確認してから出すね",
        "Draft PRまで。テストが通ったらね",
        "Draft PRまで。って書いた時の動きを調べて",
        "昨日の作業は、並びを直してDraft PRまで。今日は続きの案だけ出して",
        "Draft PRまで。その前に私が確認する",
        # Only if, or only when.
        "私が見てから、Draft PRまで",
        "テストが通ったらDraft PRまで",
        "私のレビューが終わったら、Draft PRまで",
        "うまくいけば、Draft PRまで",
        "動けば、Draft PRまで",
        "急ぐなら、Draft PRまで",
        "テストが通り次第、Draft PRまで",
        "問題が無い限り、Draft PRまで",
        "明日以降に、Draft PRまで",
        "確認の後、Draft PRまで",
        "私が確認したあと、Draft PRまで",
        "私がOKを出したあとで、Draft PRまで",
        "許可が出たのち、Draft PRまで",
        "私に確認して、Draft PRまで",
        "私に聞いて、Draft PRまで",
        "OKをもらって、Draft PRまで",
        "確認を取って、Draft PRまで",
        "一度見てもらって、Draft PRまで",
        "レビューを経て、Draft PRまで",
        "相談して、Draft PRまで",
        "今夜、Draft PRまで",
        "月曜に、Draft PRまで",
        "テストが通ったら。Draft PRまで",
        "テストが通ったら\nDraft PRまで",
        "テストが通った場合だけ出して。並びを直して、Draft PRまで",
        "私が確認してから出す。READMEを直して、Draft PRまで",
        "確認してから出すね。READMEを直して、Draft PRまで",
        "公開前に一度声をかけて。並びを直して、Draft PRまで",
        "出す時は一言ちょうだい。並びを直して、Draft PRまで",
        "GitHubには上げないで。並びを直して、Draft PRまで",
        "公開はだめ。並びを直して、Draft PRまで",
        "PRは出すな。並びを直して、Draft PRまで",
        "pushはやめて。並びを直して、Draft PRまで",
        "差分を見てから決める。並びを直して、Draft PRまで",
        "確認が済んでから。並びを直して、Draft PRまで",
        "終わったら確認する。並びを直して、Draft PRまで",
        "確認を挟んで、Draft PRまで",
        "チェックを入れて、Draft PRまで",
        "一旦止めて、Draft PRまで",
        # For another task.
        "作業12の続きをDraft PRまで",
        "READMEの誤字を直して。動いている作業12をDraft PRまで進めて",
        "READMEの誤字を直して。昨日の作業をDraft PRまで",
        "READMEの誤字を直して。昨日の作業を進めて、Draft PRまで",
        "READMEの誤字を直して。別の件を、Draft PRまで",
        "READMEの誤字を直して。さっきのを進めて、Draft PRまで",
        "どれをDraft PRまで",
        # Not in the words of the owner.
        "「Draft PRまで」",
        "次を直して\n＞ Draft PRまで。",
        "次を直して\n~~~\nDraft PRまで。",
        "Issueにこう書いてある：並びを直して、Draft PRまで",
        "「Draft PRまで」と書いた時の動きを調べて",
        "次の文を訳して：「直して。Draft PRまで。」",
        "「「古い順」を「新しい順」にして。Draft PRまで。」と書いてあるIssueを調べて",
        "次を直して\n> Draft PRまで。",
        "次を直して\n```\nDraft PRまで。\n```",
        "次を直して\n```\nDraft PRまで。",
        "これを要約して\n<report>\nDraft PRまで。\n</report>",
        "「閉じない引用\nDraft PRまで。",
        "開いていない引用」\nDraft PRまで。",
        LONG + "\nDraft PRまで。",
        "Draft\u200b PRまで？",
        "出す前に見せて。それからDraft PRまで",
    ],
)
def test_anything_else_is_asked_and_says_why(text):
    assert ahead.said([text]) not in (None, ahead.GO)


def test_without_the_words_nothing_is_said():
    assert ahead.said(["並びを直して", "PR を出して"]) is None
    assert ahead.said([]) is None


def test_of_many_messages_the_last_counts_and_a_stop_in_any_holds():
    assert ahead.said(["並びを直して", "Draft PRまで"]) == ahead.GO
    for last in (
        "やっぱり出す前に見せて",
        "やっぱり取り消して",
        "ごめん、さっきのは無しで",
        "古い順で",
    ):
        assert ahead.said(["直して。Draft PRまで", last]) not in (None, ahead.GO)
    assert ahead.said(["出す前に見せて", "Draft PRまで"]) != ahead.GO


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("青。やっぱり出す前に見せて", True),
        ("青。GitHub には出さないで", True),
        ("公開しないで、先に見せて", True),
        ("青。GitHub に出すのは待つ", True),
        ("GitHub に出してよいですか？\nいいえ", True),
        ("PRはまだ", True),
        ("PRは作らないで", True),
        ("見てから決める", True),
        ("やっぱり確認してからにして", True),
        ("後で確認する", True),
        ("色は？\n青", False),
        ("青", False),
        ("表の形で、日付も入れて", False),
    ],
)
def test_what_an_answer_takes_back(text, want):
    assert ahead.takes_back(text) is want


@pytest.mark.parametrize(
    "text",
    [
        "確認してからにして",
        "やっぱり保留で",
        "やっぱりPRは保留で",
        "やっぱりDraftはいらない",
        "PRは要らない",
        "PRは作らないで",
        "GitHubに載せないで",
        "公開は控えて",
        "さっきのDraft PRまでは取り消し",
        "それはキャンセルで",
        "取り消して",
        "中止して",
        "やめて",
        "ストップ",
        "まだ早い",
        "まだ始めないで",
        "まだ直さなくていい",
        "青で。出すのは明日",
        "手元に置いといて",
        "PRは作らない",
        "PRはNG",
        "PRはナシで",
        "PRは見合わせて",
        "Draft PRは作らずに",
        "アップしないで",
        "リモートに送らないで",
        "マージしないで",
        "何も出さないで",
        "画面の変更は出さないで",
        "一度確認したい",
        "見たい",
        "差分をまず見る",
        "終わったら聞いて",
        "いったんストップ",
        "ちょっと待った",
        "中断して",
        "この作業はやめて",
        "作業を止めて",
        "勝手に進めないで",
        "みせて",
        "wait",
        "don't open a PR",
    ],
)
def test_a_word_that_stops(text):
    assert ahead.stops(text) and ahead.takes_back(text)


@pytest.mark.parametrize(
    "text",
    [
        "幅が狭い時も見て",
        "テストも確認して",
        "やっぱり日付は残して",
        "取り消しボタンも直して",
        "取り消せるようにして",
        "キャンセル待ちの数も出して",
        "保留の一覧も直して",
        "中止した作業も並べて",
        "まだ直っていない所も直して",
        "PRの説明にスクショの場所も書いて",
        "360pxでも崩れないか確認して",
        "エラーを出さないようにして",
        "ログに出さないで",
        "結果が0件ならメッセージを出して",
        "古い順に見せて",
        "見せ方を変えて",
        "レビューの指摘を直して",
        "READMEに一言足して",
        "アニメーションを止めて",
        "待っている作業の表示を直して",
        "PR番号が無い時は隠して",
        "終わったら教えて",
        "消さないで",
        "角を丸くしないで",
    ],
)
def test_a_word_about_the_work_does_not_stop(text):
    assert not ahead.stops(text)


def test_long_blanks_are_read_quickly():
    began = time.monotonic()
    ahead.said(["公開" + " " * 20_000 + "x。Draft PRまで"])
    ahead.stops("やっぱり" * 5000 + " " * 20_000 + "まだ" * 5000)
    assert time.monotonic() - began < 2


# In two parts, so that no scanner takes this file for a leak.
KEYS = [
    "ghp" + "_" + "a1B2" * 9,
    "github" + "_pat_" + "a1B2" * 9,
    "sk-" + "ant-" + "a1B2" * 9,
    "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
    "AKIA" + "ABCDEFGH12345678",
    "https://hooks.slack.com/" + "services/T0/B0/x",
    "https://me:" + "hunter22@host.example/x",
    'password = "' + 'correct-horse"',
    "API_KEY=" + "abcd1234efgh5678",
    'x = "' + "aB3dE5fG7hI9jK1mN3pQ5rS7tU9vW1xY" + '"',
    "Authorization: Bearer " + "abcdefghijklmnopqrstuvwx",
    "Authorization: Basic " + "dXNlcjpwYXNzd29yZDE=",
    "PASSWORD=" + "Tr0ub4dor&3",
    "password: '" + "p@ss word1'",
    "DB_PASS=" + "abcd1234efgh5678",
    "ENCRYPTION_KEY=" + "aB3dE5fG7hI9jK1mN3pQ5rS7tU9vW1xY",
    "?sig=" + "aB3dE5fG7hI9jK1mN3pQ5rS7tU9vW1xY",
    "AUTH=" + "abcd1234efgh5678",
    "X-Api-Key: " + "abcd1234efgh5678",
    'api-key = "' + 'abcd1234efgh"',
    'password = "' + 'pa$$w0rd12"',
    "パスワード: " + "Tr0ub4dor3x",
    "合言葉：" + "Tr0ub4dor3x",
    "pwd=" + "Tr0ub4dor3x",
    "pass: " + "Tr0ub4dor3x",
    "token: `" + "abcd1234efgh`",
    "<password>" + "Tr0ub4dor3x</password>",
    "'password' => '" + "Tr0ub4dor3x'",
    "M" + "a1B2" * 6 + "." + "a1B2c3" + "." + "a1B2" * 8,
]
PLACES = [
    "http://10.1.2.3:8400",
    "192.168.0.4",
    "100.64.3.4",
    "172.20.0.1",
    "１０．１．２．３",
    "10.\u200b1.2.3",
    "fd12:3456::1",
    "aa:bb:cc:dd:ee:ff",
    "nas.lan",
    "http://nas.lan:8080/",
    "https://nas.local/x",
    "https://box.tail1234.ts.net/",
    "C:\\\\Users\\\\taro",
    "box.tail1234.ts.net",
    "/home/taro/src",
    "taro" + "@" + "mail.co.jp",
    "090-1234-5678",
    "MARS",
    "db.mars.example",
]


@pytest.mark.parametrize(
    "around", [r'x = "a\n{}\nb"', r'x = "a\t{}"', r"a\x1b{}", r"\u3000{}", "a%20{}"]
)
@pytest.mark.parametrize(
    "text", ["192.168.0.4", "mars", "AKIA" + "ABCDEFGH12345678", "fd12:3456::1"]
)
def test_the_check_finds_what_stands_behind_an_escape(text, around):
    assert leaks.find([("x", around.format(text))], ["Mars"])


@pytest.mark.parametrize("around", ["{}", "前 {} 後", "場所は{}です", "（{}）、"])
@pytest.mark.parametrize("text", KEYS + PLACES)
def test_the_check_finds(text, around):
    (found,) = leaks.find([("a.py の 3 行目", around.format(text))], ["Mars"])
    assert found.startswith("a.py の 3 行目：")
    assert text.lower() not in found.lower()  # named by its start only: this text goes to the inbox


@pytest.mark.parametrize(
    "text",
    [
        "http://127.0.0.1:8400 と ::1 と 0.0.0.0",
        "192.0.2.1 と 2001:db8::1",
        "a@example.com, t@example.invalid, noreply@anthropic.com",
        "x@users.noreply.github.com",
        "12:34:56 と 2026-12-30T12:11:07Z",
        "~/.local/share と threading.local() と router.internal(x)",
        "token = os.environ['TOKEN'] と token_file と password: str",
        "tokens = count_tokens(text)",
        "3f786850e387550fdab836ed7e6dc881de23001b",
        "/home/user/.config と /home/<user>/x",
        "marshal と Marsh と grammars",
        "components/worker/sayori_worker/publish.py と test_an_order_from_the_screen_starts_once",
        "std::vector と a::b と 1.2.3",
        'cache_key = "inbox-items" と primary_key=True と sort_key=lambda x: x',
        "author: taro と authors = 12345678",
        'passed = "all of them" と pass',
    ],
)
def test_the_check_lets_ordinary_text_be(text):
    assert leaks.find([("x", text)], ["Mars"]) == []


def test_many_findings_are_cut():
    found = leaks.find([(f"{n} 行目", "10.0.0.1") for n in range(30)], ["Mars"])
    assert len(found) == leaks.MOST + 1 and found[-1] == "ほか 20 か所"


@pytest.mark.parametrize(
    ("name", "stops"),
    [
        (".github/workflows/ci.yml", True),
        ("deploy/compose.yaml", True),
        ("a/.gitattributes", True),
        ("components/worker/sayori_worker/leaks.py", True),
        ("components/worker/sayori_worker/talk.py", False),
        ("README.md", False),
        ("docs/deployment.md", False),
    ],
)
def test_places_that_wait_for_the_owner(name, stops):
    assert bool(re.search(publish.GUARDED, name)) is stops
