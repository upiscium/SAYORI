"""The five operations on tasks, as another program calls them; and the list through 頼む."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from sayori_runner import ask, cli, task_desk, vault_ask, vault_tasks

from .test_vault_ask import MILK, NOW, PAPER, FakeVault, task, vault


def desk(v: FakeVault | None, op: str, **args: Any) -> dict[str, Any]:
    with mock.patch.object(vault_ask, "connect", return_value=v):
        return task_desk.call(op, args, {}, NOW)


def refs(v: FakeVault) -> dict[str, str]:
    return {t["title"]: t["ref"] for t in desk(v, "list")["tasks"]}


class DeskTest(unittest.TestCase):
    def test_add_list_done_and_undo(self) -> None:
        v = vault()
        added = desk(v, "add", title="本を返す", due="2026-12-24")
        self.assertTrue(added["ok"])
        self.assertEqual(added["text"], "タスク『本を返す』を入れた（期限 2026-12-24）。")
        self.assertIn("本を返す〔12/24（木）〕", desk(v, "list", range="week")["text"])
        done = desk(v, "done", ref=refs(v)["本を返す"], title="本を返す")
        self.assertTrue(done["ok"])
        self.assertNotIn("本を返す", refs(v))
        self.assertTrue(desk(v, "undo", action=json.loads(json.dumps(done["action"])))["ok"])
        self.assertIn("本を返す", refs(v))
        self.assertTrue(desk(v, "undo", action=added["action"])["ok"])
        self.assertNotIn("本を返す", refs(v))

    def test_a_ref_stays_when_the_places_move(self) -> None:
        v = vault()
        before = refs(v)
        desk(v, "done", ref=before["牛乳を買う"])
        self.assertEqual(refs(v), {"論文の図": before["論文の図"]})
        gone = desk(v, "done", ref=before["牛乳を買う"])
        self.assertEqual((gone["ok"], gone["why"]), (False, "not_found"))

    def test_a_ref_with_another_title_changes_nothing(self) -> None:
        v = vault()
        was = v.text(PAPER)
        answer = desk(v, "done", ref=refs(v)["論文の図"], title="牛乳を買う")
        self.assertEqual(answer["why"], "not_found")
        self.assertEqual(answer["tasks"][0]["title"], "論文の図")
        self.assertEqual(v.text(PAPER), was)

    def test_the_same_title_is_not_added_twice_unless_wanted(self) -> None:
        v = vault()
        self.assertEqual(desk(v, "add", title="牛乳を買う")["why"], "exists")
        self.assertTrue(desk(v, "add", title="牛乳を買う", again=True)["ok"])

    def test_move_and_drop(self) -> None:
        v = vault()
        self.assertTrue(desk(v, "move", ref=refs(v)["論文の図"], due="2026-12-30")["ok"])
        self.assertIn("due: 2026-12-30", v.text(PAPER))
        dropped = desk(v, "drop", ref=refs(v)["牛乳を買う"])
        self.assertEqual(dropped["text"], "タスク『牛乳を買う』をやめた。")
        self.assertIn("status: cancelled", v.text(MILK))
        self.assertIn("completed:\n", v.text(MILK))
        self.assertTrue(desk(v, "undo", action=dropped["action"])["ok"])
        self.assertEqual(v.text(MILK), task("牛乳を買う", "2026-12-23"))

    def test_what_was_closed_elsewhere_since_the_list_stays_as_it_is(self) -> None:
        for closed in ("done", "cancelled"):
            for op in ("done", "drop"):
                v = vault()
                ref, read = refs(v)["牛乳を買う"], vault_ask.load

                def late(
                    *args: Any, read: Any = read, v: FakeVault = v, closed: str = closed
                ) -> Any:
                    ctx = read(*args)
                    v.put(MILK, v.text(MILK).replace("status: todo", f"status: {closed}"))
                    return ctx

                with mock.patch.object(vault_ask, "load", side_effect=late):
                    answer = desk(v, op, ref=ref)
                self.assertEqual((answer["ok"], answer["why"]), (False, "failed"))
                self.assertIn("もう閉じられて", answer["text"])
                self.assertIn(f"status: {closed}", v.text(MILK))

    def test_nothing_is_written_for_what_cannot_be_checked(self) -> None:
        v = vault()
        files = dict(v.files)
        for op, args in (
            ("add", {"title": "  "}),
            ("add", {"title": "x", "due": "2026-02-30"}),
            ("move", {"ref": refs(v)["論文の図"]}),
            ("list", {"range": "tomorrow"}),
            ("undo", {"action": {"kind": "ledger_add"}}),
            ("format", {}),
        ):
            with self.subTest(op=op, args=args):
                self.assertEqual(desk(v, op, **args)["why"], "bad")
        self.assertEqual(v.files, files)

    def test_a_list_kept_by_an_older_version_is_read_once_more(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            v, cache = vault(), Path(tmp) / "vault-tasks.json"
            vault_ask.load(v, cache)
            kept = json.loads(cache.read_text(encoding="utf-8"))
            del kept[MILK]["completed"]
            cache.write_text(json.dumps(kept), encoding="utf-8")
            v.gets.clear()
            vault_ask.load(v, cache)
            self.assertEqual([p for p in v.gets if p.startswith("02-Task/")], [MILK])

    def test_no_settings_and_no_connection(self) -> None:
        self.assertEqual(desk(None, "list")["why"], "not_set")
        v = vault()
        v.fail = True
        self.assertEqual(desk(v, "list")["why"], "unreachable")

    def test_the_command_reads_and_writes_json(self) -> None:
        out = io.StringIO()
        with mock.patch.object(vault_ask, "connect", return_value=vault()):
            code = cli.main(
                ["tasks", "list"],
                env={},
                now=lambda: NOW,
                stdin=io.StringIO('{"range": "week"}'),
                stdout=out,
            )
        self.assertEqual(code, 0)
        self.assertEqual([t["title"] for t in json.loads(out.getvalue())["tasks"]], ["牛乳を買う"])


def request(*talk: str) -> dict[str, Any]:
    kinds = ("asked", "answered")
    return {
        "id": 1,
        "state": "requested",
        "events": [{"type": kinds[n % 2], "body": body} for n, body in enumerate(talk)],
    }


class AskTest(unittest.TestCase):
    """頼む with what the model answers given."""

    def handle(self, v: FakeVault | None, item: dict[str, Any], *ops: dict[str, Any]) -> ask.Result:
        answer = {"outcome": "done", "text": "作り話の一覧", "vault": list(ops)}
        session = mock.Mock(answer=answer, usage={}, all_calls=lambda: ())
        with (
            mock.patch.object(vault_ask, "connect", return_value=v),
            mock.patch.object(ask.claude_cli, "run", return_value=session) as run,
        ):
            result = ask.handle_requested(item, {}, NOW)
        self.started = run.called
        return result

    def test_the_plain_question_is_answered_with_no_model(self) -> None:
        result = self.handle(vault(), request("残ってるタスクって何だっけ？"))
        self.assertFalse(self.started)
        self.assertEqual((result.outcome, result.actions), ("done", ()))
        self.assertIn("残っているタスクは2件です。", result.text)
        off = self.handle(None, request("残ってるタスクは？"))
        self.assertEqual((off.outcome, off.text), ("failed", vault_ask.NOT_SET))

    def test_the_models_own_words_are_never_the_list(self) -> None:
        result = self.handle(
            vault(), request("今日のタスクは？"), {"kind": "task_list", "range": "today"}
        )
        self.assertTrue(self.started)
        self.assertEqual(result.text, "今日までのタスクはありません。")

    def test_done_and_what_is_left_in_one_request(self) -> None:
        result = self.handle(
            vault(),
            request("牛乳は買った。あと何が残ってる？"),
            {"kind": "task_done", "task": 1},
            {"kind": "task_list"},
        )
        self.assertEqual(len(result.actions), 1)
        self.assertTrue(result.text.startswith("タスク『牛乳を買う』を終わりにした。"))
        self.assertIn("残っているタスクは1件です。", result.text)
        self.assertNotIn("- 牛乳を買う", result.text)

    def test_two_of_one_title_are_asked_about_once(self) -> None:
        other = "02-Task/2026/12/20261221-100000-000-牛乳を買う.md"
        v = vault(**{other: task("牛乳を買う", "2026-12-30")})
        first = self.handle(v, request("牛乳は買った"), {"kind": "task_done", "task": 1})
        self.assertEqual((first.outcome, first.actions), ("needs_answer", ()))
        self.assertIn("1. 牛乳を買う〔2026-12-23〕\n2. 牛乳を買う〔2026-12-30〕", first.text)
        self.assertIn("status: todo", v.text(MILK))
        again = self.handle(
            v, request("牛乳は買った", first.text, "2"), {"kind": "task_done", "task": 2}
        )
        self.assertEqual(again.outcome, "done")
        self.assertIn("status: done", v.text(other))
        self.assertIn("status: todo", v.text(MILK))

    def test_a_task_that_is_dropped_can_be_undone_in_the_inbox(self) -> None:
        v = vault()
        result = self.handle(v, request("牛乳はやっぱりやめた"), {"kind": "task_drop", "task": 1})
        self.assertIn(result.actions[0]["kind"], vault_ask.VAULT_KINDS)
        self.assertEqual(vault_ask.undo(result.actions, v).outcome, "undone")
        self.assertEqual(vault_tasks.read_task(v.text(MILK)).status, "todo")  # type: ignore[union-attr]
