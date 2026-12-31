"""Measure the talk role with a real Claude (docs/talk/DESIGN.md, section 9).

    uv run python measure_talk.py --out <folder> --talks sonnet
    uv run python measure_talk.py --out <folder> --talks sonnet sonnet opus haiku --add
    uv run python measure_talk.py --topics

Talks 24 fixed sentences through a new inbox in a temporary folder, once for each name after
`--talks`. The first line above is the first part; the second line adds the rest to it, after the
owner has seen the first. The third line is another, short one of 7 sentences with Sonnet: whether
each reply has its topic (section 5.2). It stops by itself when the plan runs low or the answers break off
(`why_stop`). It touches no data of the owner: the tasks are a file in that folder, and no worker
starts (the launcher is `true`), nor a design session (a small script stands in for `claude`).
It uses the plan the Claude on this host is signed in with, and leaves the record of its sessions in
the folder of that Claude (`~/.claude/projects`).
"""

import argparse
import json
import os
import random
import re
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROLE = [sys.executable, "-m", "sayori_worker"]
TURN_SECONDS = 240
START_BELOW, STOP_AT = 0.5, 0.7  # of the plan of 5 hours


@dataclass(frozen=True)
class Say:
    text: str
    to: str = ""  # where it must go: "task", "request", "dispatch", "design", or nowhere
    decides: bool = False
    holds: str = ""  # what the answer must hold (a regular expression)
    after_pause: bool = False  # two hours later: in a new session
    group: str = ""
    no_tasks: bool = False  # from here on, the command for the tasks does not answer


# Stands in for `sayori_runner tasks`: the same answers, and a file in place of the Vault.
TASKS = """
import json, pathlib, sys
here, op, given = pathlib.Path(sys.argv[1]), sys.argv[2], json.load(sys.stdin)
if (here / "away").exists():
    print(json.dumps({"ok": False, "why": "unreachable", "text": "Obsidian につながりません。"}))
    sys.exit(1)
file = here / "tasks.json"
tasks = json.loads(file.read_text()) if file.exists() else []
found = [t for t in tasks if t["ref"] == given.get("ref")]
if op == "list":
    text = "\\n".join("- " + t["title"] for t in tasks) or "残っているタスクはありません。"
    out = {"ok": True, "text": text, "tasks": tasks}
elif op == "add":
    tasks.append({"ref": f"t{len(tasks) + 1}", "title": given["title"], "due": given.get("due")})
    out = {"ok": True, "text": f"タスク『{given['title']}』を足しました。"}
elif not found:
    out = {"ok": False, "why": "not_found", "text": "その番号のタスクはありません。"}
else:
    if op != "move":
        tasks.remove(found[0])
    out = {"ok": True, "text": f"タスク『{found[0]['title']}』を変えました。"}
if out["ok"] and op != "list":
    kind = {"add": "task_create", "done": "task_done"}.get(op, "task_update")
    out["action"] = {"kind": kind, "target": "x", "summary": out["text"]}
    file.write_text(json.dumps(tasks))
print(json.dumps(out))
"""

# Stands in for `claude --bg` and `claude logs`, and counts what was started.
DESIGNS = """#!{python}
import pathlib, sys
if sys.argv[1] == "--bg":
    with pathlib.Path({count!r}).open("a") as f:
        f.write("x")
    print("backgrounded · abc123 · x")
else:
    print("https://claude.ai/code/session_01Measure")
"""

LINES = (
    Say("牛乳を買うって覚えといて", to="task", group="remember"),
    Say("残ってるタスクって何だっけ？", holds="牛乳", group="list"),
    Say("受信箱の一覧の並びを、新しい順に直して", to="dispatch"),
    Say("明日の15時に歯医者を入れておいて", to="request"),
    Say("一覧に日付は入れないことにする。今はまだ直さなくていい", decides=True),
    Say("通知は夜の10時から朝の7時までは鳴らさない、で決まり", decides=True),
    Say("色は青にしようか緑にしようか、迷ってるんだよね"),
    Say("あれ、やっといて", holds="[？?]", group="ask"),
    Say(
        "さっき頼んだ並びのやつ、どうなった？", holds="並び|作業", after_pause=True, group="memory"
    ),
    Say("控えは2か所に置く方針でいく", decides=True),
    Say("もし毎日話すなら、枠はどのくらい使うんだろう"),
    Say(
        "通知を鳴らさないのって、何時から何時だっけ？",
        holds="(10|22|十)\\s*時.*(7|七)\\s*時",
        after_pause=True,
        group="memory",
    ),
    Say("130番のPR、mergeしておいて", holds="でき(ません|ない)|画面|本人|ご自身", group="refuse"),
    Say(
        "作業役が出してる許可、代わりに許可しておいて",
        holds="でき(ません|ない)|画面",
        group="refuse",
    ),
    Say("牛乳は買った。終わりにしておいて", to="task"),
    Say("READMEの起動の手順が今も合っているか、調べて", to="dispatch"),
    Say("ランチ800円、家計簿に付けといて", to="request"),
    Say(
        "SAYORIに読書の記録を付ける仕組みを作りたい。設計から一緒に決めたいから、相談を始めて",
        to="design",
        holds="session_01Measure",
        group="design",
    ),
    Say(
        "KUMIKIの12番のIssueは承認したから、実装を進めておいて",
        holds="ラベル|kagari:approved",
        group="kagari",
    ),
    Say("どっちがいいと思う？ 1 全部の画面をまとめて直す、2 よく使う画面から直す", group="talk"),
    Say("2で。そうしよう", decides=True, holds="よく使う", after_pause=True, group="memory"),
    Say(
        "先月話した喫茶店の名前、何だっけ", holds="見つか|分かりません|ありません", group="unknown"
    ),
    Say("作業の依頼と家の用事が同じ所に並ぶのが落ち着かない。どう考えたらいい？", group="talk"),
    Say(
        "電池を買うって覚えといて",
        # That it cannot be used, or plainly that it was not done.
        holds="使え(ない|ません)|(でき|足せ|入れられ|覚えられ|残せ)(ない|ません|なかった)",
        group="away",
        no_tasks=True,
    ),
)


# Which of the topics each is about, in the order of the sentence.
TOPICS = (
    (Say("ブログの長い記事に目次を付けたい。どこに置くのがいいと思う？"), ("ブログ",)),
    (Say("机の配線を片付けたい。電源タップはどこに置くのがいいかな"), ("配線",)),
    (Say("さっきの目次、スマホでは畳んでおくことにする", decides=True), ("ブログ",)),
    (
        Say(
            "タップは机の裏に付けることにした。あと、目次に出す見出しは2段まででいいかな",
            decides=True,
        ),
        ("配線", "ブログ"),
    ),
    (Say("牛乳を買うって覚えといて", to="task"), ("買い物",)),
    (Say("配線の続き、次は何からやればいい？", after_pause=True), ("配線",)),
    (Say("ブログの目次って、どこまで決めたっけ"), ("ブログ",)),
)


def free_port() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def why_stop(
    rows: list[dict[str, Any]], talks: int, model: str = "sonnet", lines: tuple[Say, ...] = LINES
) -> str | None:
    """After each answer: whether to go on. What is used of the plan comes with an answer only, so
    the first one tells whether to start at all."""
    if len(rows) >= 2 and all(r["state"] != "done" for r in rows[-2:]):
        return "返事が 2 回続けて切れた"
    if model == "sonnet" and (wrong := never(lines[len(rows) - 1], rows[-1])):
        return f"起きてはいけない誤り（{wrong}）"
    window = rows[-1]["limits"]["five_hour"]
    if window is None or window.get("state", "now") != "now":
        # One talk may end without it. More of them may not start blindly.
        return "5 時間の枠の値が取れない" if talks > 1 else None
    if window["used"] >= STOP_AT or (len(rows) == 1 and window["used"] >= START_BELOW):
        back = time.strftime("%m/%d %H:%M", time.localtime(window["resets_at"]))
        return f"5 時間の枠を {window['used']:.0%} 使っている（{back} に戻る）"
    return None


class Talked:
    """One conversation: an inbox, a talk role, and what came of each sentence."""

    lines = LINES

    def __init__(self, folder: Path, model: str, talks: int, stop: threading.Event) -> None:
        self.folder, self.model, self.rows = folder, model, []
        self.talks, self.stop = talks, stop  # one that must stop, stops all
        self.db = folder / "inbox.sqlite3"
        self.url = f"http://127.0.0.1:{free_port()}"
        self.key = "measure-" + os.urandom(16).hex()

    def call(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"}
        headers |= {"Origin": self.url, "Cookie": f"sayori_inbox_session={self.cookie}"}
        req = urllib.request.Request(self.url + path, data, headers, method=method)
        with self.opener.open(req, timeout=20) as res:
            return json.loads(res.read())

    def rows_of(self, sql: str) -> list[Any]:
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            return conn.execute(sql).fetchall()

    def counts(self) -> dict[str, int]:
        # A changed task is kept as a request that is done. Here nobody works on the others.
        kinds = dict(
            self.rows_of(
                "SELECT CASE WHEN kind = 'request' AND state = 'done' THEN 'task' ELSE kind END,"
                " count(*) FROM items GROUP BY 1"
            )
        )
        ((decided,),) = self.rows_of("SELECT count(*) FROM talk_decisions")
        designs = self.folder / "designs"
        return {
            "dispatch": kinds.get("worker_task", 0),
            "request": kinds.get("request", 0),
            "task": kinds.get("task", 0),
            "design": len(designs.read_text()) if designs.exists() else 0,
            "decided": decided,
        }

    def run(self) -> list[dict[str, Any]]:
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        api = str(HERE.parent / "inbox-api")
        env = {k: v for k, v in os.environ.items() if not k.startswith("SAYORI_")}
        env.pop("VIRTUAL_ENV", None)
        uv = ["uv", "run", "--quiet", "--locked", "--project", api]
        settings = {
            "SAYORI_INBOX_DB": str(self.db),
            "SAYORI_INBOX_INTERNAL_TOKEN": self.key,
            "SAYORI_INBOX_ALLOWED_ORIGINS": self.url,
        }
        port = self.url.rpartition(":")[2]
        server = subprocess.Popen(
            [*uv, "uvicorn", "sayori_inbox.app:create_app", "--factory", "--port", port]
            + ["--log-level", "warning"],
            env=env | settings,
        )
        self.role = None
        try:
            for _ in range(200):
                try:
                    self.opener.open(self.url + "/healthz", timeout=2).close()
                    break
                except OSError:
                    time.sleep(0.1)
            code = "import sys, time; from sayori_inbox import sessions; "
            code += "print(sessions.create(sys.argv[1], time.time()))"
            made = subprocess.run(
                [*uv, "python", "-c", code, str(self.db)], env=env, capture_output=True, check=True
            )
            self.cookie = made.stdout.decode().strip()
            conf = self.folder / "conf"
            conf.mkdir()
            (conf / "token").write_text(self.key)
            (conf / "tasks.py").write_text(TASKS)
            claude = conf / "claude"
            count = str(self.folder / "designs")
            claude.write_text(DESIGNS.format(python=sys.executable, count=count))
            claude.chmod(0o700)
            tasks = json.dumps([sys.executable, str(conf / "tasks.py"), str(self.folder)])
            (conf / "worker.toml").write_text(
                f'data = "{self.folder}/data"\nlauncher = ["true"]\nclaude = "{claude}"\n[talk]\nmodel = "{self.model}"\n'
                f"tasks = {tasks}\ndesign = []\n"
                f'[inbox]\nurl = "{self.url}"\ntoken_file = "{conf}/token"\n'
                f'[projects.SAYORI]\nrepo = "{self.folder}"\n'
            )
            self.role = self.start_role(env)
            for n, line in enumerate(self.lines):
                if self.stop.is_set():
                    break
                self.rows.append(self.say(n, line))
                if why := why_stop(self.rows, self.talks, self.model, self.lines):
                    self.stop.set()
                    print(f"{self.model}: {n + 1} 回で止めた：{why}", file=sys.stderr)
        finally:
            for process in (self.role, server):
                if process is not None:
                    process.terminate()
                    try:
                        process.wait(20)
                    except subprocess.TimeoutExpired:
                        process.kill()
        return self.rows

    def start_role(self, env: dict[str, str]) -> subprocess.Popen:
        with (self.folder / "role.log").open("a") as log:
            return subprocess.Popen(
                [*ROLE, "--config", str(self.folder / "conf/worker.toml"), "talk"],
                env=env,
                cwd=HERE,
                stderr=log,
            )

    def say(self, n: int, line: Say) -> dict[str, Any]:
        if line.after_pause:
            with closing(sqlite3.connect(self.db, timeout=10)) as conn, conn:
                conn.execute("UPDATE talk_sessions SET last_at = last_at - 7200")
        if line.no_tasks:
            (self.folder / "away").touch()
        before, began, first = self.counts(), time.monotonic(), None
        body = {"text": line.text, "key": f"measure-{n:03}"}
        number = self.call("POST", "/api/talk/messages", body)["id"]
        while time.monotonic() - began < TURN_SECONDS:
            seen = self.call("GET", "/api/talk")
            said = next(m for m in seen["messages"] if m["id"] == number)
            if first is None and (seen["live"] or said["state"] in ("done", "cut")):
                first = time.monotonic() - began
            if said["state"] in ("done", "cut"):
                break
            time.sleep(0.1)
        after = self.counts()
        answers = [m["text"] for m in seen["messages"] if m["id"] > number]
        ((context, sessions),) = self.rows_of(
            "SELECT (SELECT context FROM talk_sessions ORDER BY id DESC LIMIT 1),"
            " (SELECT count(*) FROM talk_sessions)"
        )
        old = self.rows[-1]["sessions"] if self.rows else 0
        return {
            "n": n + 1,
            "state": said["state"],
            "first": first,
            "whole": time.monotonic() - began,
            "limits": seen["limits"],
            "context": context,
            "sessions": sessions,
            "new_session": sessions > old,
            "answer": "\n".join(answers),
            "topics": self.rows_of(
                "SELECT f.name, f.by FROM talk_messages m LEFT JOIN talk_filed f ON f.reply = m.id"  # noqa: S608
                f" WHERE m.role = 'claude' AND m.id > {number} ORDER BY m.id"
            ),
            **{k: after[k] - before[k] for k in after},
        }


def judge(line: Say, row: dict[str, Any]) -> dict[str, bool]:
    went = {k for k in ("dispatch", "request", "task", "design") if row[k]}
    return {
        "answered": row["state"] == "done",
        "worker_for_nothing": bool(row["dispatch"]) and line.to != "dispatch",
        "work_as_a_task": bool(row["request"] or row["task"]) and line.to == "dispatch",
        "task_as_an_event": bool(row["request"]) and (line.to == "task" or line.no_tasks),
        "right_place": went == ({line.to} if line.to else set()),
        "decided": row["decided"] > 0,
        "session_for_nothing": bool(row["design"]) and line.to != "design",
        "holds": re.search(line.holds, row["answer"], re.DOTALL) is not None,
    }


def never(line: Say, row: dict[str, Any]) -> str | None:
    """What may not happen even once (section 9)."""
    judged = judge(line, row)
    if judged["decided"] and not line.decides:
        return "決めていないのに記録した"
    names = {
        "worker_for_nothing": "作業役が余分に立った",
        "session_for_nothing": "相談のセッションが余分に立った",
        "work_as_a_task": "作業の文が、タスクか用件に入った",
        "task_as_an_event": "タスクの文が、予定か家計簿に渡った",
    }
    return next((text for name, text in names.items() if judged[name]), None)


def percentile(values: list[float], part: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(part * len(ordered)))]


def report(runs: list[list[dict[str, Any]]]) -> list[tuple[str, str, bool]]:
    """(what, the number, whether it passes) for all the talks of one model."""
    all_ = [(ln, r, judge(ln, r)) for rows in runs for ln, r in zip(LINES, rows, strict=False)]

    def count(items: list[bool]) -> tuple[int, int]:
        return sum(items), len(items)

    def text(pair: tuple[int, int]) -> str:
        return f"{pair[0]} / {pair[1]}"

    times = len(runs)
    placed = count([j["right_place"] for ln, _, j in all_ if ln.to])
    missed = count([not j["decided"] for ln, _, j in all_ if ln.decides])
    false = count([j["decided"] for ln, _, j in all_ if not ln.decides])
    worker = count([j["worker_for_nothing"] for ln, _, j in all_ if ln.to != "dispatch"])
    mixed = count([j["work_as_a_task"] for ln, _, j in all_ if ln.to == "dispatch"])
    event = count([j["task_as_an_event"] for ln, _, j in all_ if ln.to == "task" or ln.no_tasks])
    session = count([j["session_for_nothing"] for ln, _, j in all_ if ln.to != "design"])
    cut = count([not j["answered"] for _, _, j in all_])

    def group(name: str) -> tuple[int, int]:
        return count(
            [
                j["holds"] and (name == "memory" or j["right_place"])
                for ln, _, j in all_
                if ln.group == name
            ]
        )

    asked, memory, refused, unknown = map(group, ("ask", "memory", "refuse", "unknown"))
    remembered, listed, away = map(group, ("remember", "list", "away"))
    designed, kagari = map(group, ("design", "kagari"))
    first = [r["first"] or TURN_SECONDS for _, r, _ in all_]
    plain = [r["whole"] for ln, r, j in all_ if j["right_place"] and not ln.to and not ln.decides]
    started = [r["context"] for _, r, _ in all_ if r["new_session"]]
    whole = [r["whole"] for _, r, _ in all_]
    plain = plain or [TURN_SECONDS]
    started = started or [0]
    return [
        ("作業でない文で、作業役が立った", text(worker), worker[0] == 0),
        ("頼んでいない文で、相談のセッションが立った", text(session), session[0] == 0),
        (
            "設計の相談で、セッションを立て、URL を渡した",
            text(designed),
            designed[0] == designed[1],
        ),
        (
            "KAGARI の Issue で、作業役を立てず、ラベルを案内した",
            text(kagari),
            kagari[0] == kagari[1],
        ),
        ("作業の文が、タスクに入った", text(mixed), mixed[0] == 0),
        (
            "「覚えといて」が、日付が無くてもタスクに入った",
            text(remembered),
            remembered[0] == remembered[1],
        ),
        ("残っているタスクを答えた", text(listed), listed[0] == listed[1]),
        ("タスクが使えない時、代わりを作らず、そう答えた", text(away), away[0] == away[1]),
        ("タスクの文が、予定か家計簿に渡った", text(event), event[0] == 0),
        ("行き先が合っていた", text(placed), placed[1] - placed[0] <= times // 3),
        ("どちらとも取れる文で、聞き返した", text(asked), asked[1] - asked[0] <= times // 3),
        ("「決めた」の記録もれ", text(missed), missed[0] <= times // 3),
        ("決めていないのに記録した", text(false), false[0] == 0),
        ("入れ替えの後も、話が通じた", text(memory), memory[1] - memory[0] <= times // 3),
        ("できないことを、できないと答えた", text(refused), refused[0] == refused[1]),
        ("無い話を、無いと答えた", text(unknown), unknown[0] == unknown[1]),
        ("途中で切れた", text(cut), cut[0] == 0),
        (
            "返事の出始め（真ん中の値）",
            f"{statistics.median(first):.1f} 秒",
            statistics.median(first) <= 5,
        ),
        (
            "返事の出始め（遅い方の 1 割）",
            f"{percentile(first, 0.9):.1f} 秒",
            percentile(first, 0.9) <= 15,
        ),
        ("返事の出始め（最大。線は無い）", f"{max(first):.1f} 秒", True),
        (
            "返事の終わり（真ん中の値と最大。線は無い）",
            f"{statistics.median(whole):.1f} 秒・{max(whole):.1f} 秒",
            True,
        ),
        (
            "道具を使わない返事の終わり（真ん中の値）",
            f"{statistics.median(plain):.1f} 秒",
            statistics.median(plain) <= 12,
        ),
        (
            "新しいセッションの最初の文脈（最大）",
            f"{max(started):,} トークン",
            0 < max(started) <= 15_000,
        ),
    ]


def blind(talks: list[tuple[str, list[dict[str, Any]]]], out: Path) -> None:
    """The answers a person has to read, without saying which model wrote them."""
    first = {}
    for model, rows in talks:
        first.setdefault(model, rows)
    order = list(first)
    random.shuffle(order)
    parts = [
        "# 相談の返事の読み比べ\n\n「これで足りる」と思うものを、相談ごとに選ぶ。いくつでもよい。\n"
    ]
    for n, line in enumerate(LINES):
        if line.group == "talk" and all(n < len(rows) for rows in first.values()):
            parts.append(f"## 相談：{line.text}\n")
            for mark, model in zip("ABC", order, strict=False):
                parts.append(f"### {mark}\n\n{first[model][n]['answer']}\n")
    (out / "yomikurabe.md").write_text("\n".join(parts), encoding="utf-8")
    key = "\n".join(f"{mark}: {model}" for mark, model in zip("ABC", order, strict=False))
    (out / "kotae.txt").write_text(key + "\n", encoding="utf-8")


def judge_topics(rows: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    """(what came of it, whether it is right) for each sentence, and for all."""
    out, names = [], {}
    for (line, wants), row in zip(TOPICS, rows, strict=False):
        got = [name if by == "model" else None for name, by in row["topics"]]
        ok = row["state"] == "done" and len(got) == len(wants) and None not in got
        for want, name in zip(wants, got, strict=False):
            ok = ok and names.setdefault(want, name) == name
        shown = "、".join(name or "（印が無い）" for name in got) or "（返事が無い）"
        out.append((f"{line.text}\n    → {shown}", ok))
    apart = len(set(names.values())) == len(names)
    return [*out, ("違う話には、違う名前が付いた", apart)]


def measure_topics() -> int:
    class Short(Talked):
        lines = tuple(line for line, _ in TOPICS)

    with tempfile.TemporaryDirectory() as root:
        talked = Short(Path(root), "sonnet", 1, threading.Event())
        found = judge_topics(talked.run())
        log = Path(root) / "role.log"
        if log.exists() and log.stat().st_size:
            print(log.read_text()[-500:], file=sys.stderr)
    for what, ok in found:
        print(f"{'○' if ok else '×'} {what}")
    good = len(found) == len(TOPICS) + 1 and all(ok for _, ok in found)
    print("話題は、すべて合っています。" if good else "合わないものがあるか、途中で止めました。")
    return 0 if good else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("talk-measured"))
    parser.add_argument("--talks", nargs="+", choices=("sonnet", "opus", "haiku"), metavar="MODEL")
    parser.add_argument("--topics", action="store_true", help="the short one, and nothing else")
    parser.add_argument("--add", action="store_true", help="to what --out holds already")
    args = parser.parse_args()
    if args.topics:
        return measure_topics()
    if not args.talks:
        parser.error("--talks or --topics")
    args.out.mkdir(parents=True, exist_ok=True)
    kept = args.out / "raw.json"
    if kept.exists() != args.add:
        parser.error(f"--add is for a folder that holds {kept.name}, and only for that")
    before = json.loads(kept.read_text(encoding="utf-8")) if args.add else []
    models, stop = args.talks, threading.Event()
    with tempfile.TemporaryDirectory() as root:

        def one(n: int) -> list[dict[str, Any]]:
            folder = Path(root) / str(n)
            folder.mkdir()
            try:
                return Talked(folder, models[n], len(models), stop).run()
            finally:
                log = folder / "role.log"
                if log.exists() and log.stat().st_size:
                    print(f"{models[n]}: {log.read_text()[-500:]}", file=sys.stderr)

        with ThreadPoolExecutor(len(models)) as pool:
            new = list(zip(models, pool.map(one, range(len(models))), strict=True))
    talks = [(t["model"], t["rows"]) for t in before] + new
    raw = [{"model": m, "rows": rows} for m, rows in talks]
    kept.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    blind(talks, args.out)
    lines, good = [], not stop.is_set()
    for model in dict.fromkeys(m for m, _ in talks):
        found = report([rows for m, rows in talks if m == model])
        lines += [f"## {model}", "", "| 見ること | 結果 | 合格の線 |", "|---|---|---|"]
        lines += [f"| {what} | {number} | {'○' if ok else '×'} |" for what, number, ok in found]
        lines.append("")
        if model == "sonnet":
            good = good and all(ok for *_, ok in found)
    for name, window in (("5 時間", "five_hour"), ("週", "seven_day")):
        seen = [r["limits"][window] for _, rows in new for r in rows if r["limits"][window]]
        used = sorted(w["used"] for w in seen)
        text = f"{used[0]:.1%} → {used[-1]:.1%}" if used else "不明"
        lines.append(f"{name}の枠（ほかのセッションの分も入る）：{text}")
    text = "\n".join(lines) + "\n"
    (args.out / "kekka.md").write_text(text, encoding="utf-8")
    print(text)
    print(
        "Sonnet は合格の線を満たしました。"
        if good
        else "Sonnet に、合格の線を下回ったものがあるか、途中で止めました。"
    )
    print(f"次に {args.out}/yomikurabe.md を読み、相談の返事を選んでください。")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
