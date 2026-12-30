"""Tasks and the ledger for 頼んだ用件: the runner writes, checks first, and undoes only
what is still as it left it."""

import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

from sayori_runner import ask, vault_ask, vault_ledger, vault_tasks
from sayori_runner.claude_cli import Session
from sayori_runner.vault_dav import Conflict, Entry, File, Unconfirmed, VaultError

NOW = datetime(2026, 12, 22, 1, 0, 5, 123000, tzinfo=UTC)  # 10:00:05.123 in Japan
TEMPLATE = "---\ntype: task\ntitle:\n---\n# __TITLE__\n## Memo\n"
MONTHLY = 'target_month: "<% tp.file.title %>"\n# 今月の支出\n\n# 今月の収入\n\n# 今月の勤務\n'
NOTE = "01-MonthlyNote/2026/2026-12.md"
MILK = "02-Task/2026/12/20261220-090000-000-牛乳を買う.md"
PAPER = "02-Task/2026/12/20261221-090000-000-論文の図.md"


class FakeVault:
    """The methods of vault_dav.Vault over a dict. The version changes with every write."""

    def __init__(self, files: dict[str, str] | None = None) -> None:
        self.files: dict[str, tuple[bytes, str]] = {}
        self.n = 0
        self.gets: list[str] = []
        self.fail = False
        self.before_replace: Any = None
        for path, text in (files or {}).items():
            self.put(path, text)

    def put(self, path: str, text: str) -> str:
        self.n += 1
        self.files[path] = (text.encode("utf-8"), f'"v{self.n}"')
        return self.files[path][1]

    def text(self, path: str) -> str:
        return self.files[path][0].decode("utf-8")

    def _check(self) -> None:
        if self.fail:
            raise VaultError("connection failed")

    def get(self, path: str) -> File | None:
        self._check()
        self.gets.append(path)
        return File(*self.files[path]) if path in self.files else None

    def list(self, directory: str) -> list[Entry]:
        self._check()
        return [Entry(p, e) for p, (_, e) in self.files.items() if p.startswith(directory + "/")]

    def create(self, path: str, data: bytes) -> str:
        self._check()
        if path in self.files:
            raise Conflict("http 412")
        return self.put(path, data.decode("utf-8"))

    def replace(self, path: str, data: bytes, etag: str) -> str:
        self._check()
        if self.before_replace:
            hook, self.before_replace = self.before_replace, None
            hook()
        if path not in self.files or self.files[path][1] != etag:
            raise Conflict("http 412")
        return self.put(path, data.decode("utf-8"))

    def delete(self, path: str, etag: str) -> None:
        self._check()
        if path not in self.files or self.files[path][1] != etag:
            raise Conflict("http 412")
        del self.files[path]


def task(title: str, due: str | None = None, start: str | None = None) -> str:
    return vault_tasks.build_task(title, "2026-12-20", TEMPLATE, start, due)


def vault(**more: str) -> FakeVault:
    return FakeVault(
        {
            vault_ask.TASK_TEMPLATE: TEMPLATE,
            vault_ask.MONTHLY_TEMPLATE: MONTHLY,
            MILK: task("牛乳を買う", "2026-12-23"),
            PAPER: task("論文の図"),
            NOTE: "# 今月の支出\n- old\n\n# 今月の収入\n\n# 今月の勤務\n",
        }
        | more
    )


class LoadTest(unittest.TestCase):
    def test_open_tasks_are_listed_dated_first_and_closed_ones_are_left_out(self) -> None:
        done = vault_tasks.set_done(task("済んだ", "2026-12-01"), "2026-12-02")
        v = vault(**{"02-Task/2026/12/x-済んだ.md": done, "02-Task/2026/12/y.md": "no task"})
        ctx = vault_ask.load(v)
        self.assertEqual([t.title for t in ctx.tasks], ["牛乳を買う", "論文の図"])
        self.assertEqual(ctx.tasks[0].due, "2026-12-23")
        self.assertEqual(ctx.lists, vault_ledger.DEFAULT_LISTS)

    def test_unchanged_files_are_not_read_again_and_the_cache_holds_no_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "c" / "vault-tasks.json"
            v = vault()
            vault_ask.load(v, cache)
            v.gets.clear()
            v.put(PAPER, task("論文の図", "2026-12-30"))
            ctx = vault_ask.load(v, cache)
            self.assertEqual([p for p in v.gets if p.startswith("02-Task/")], [PAPER])
            self.assertEqual(ctx.tasks[1].due, "2026-12-30")
            self.assertNotIn("Memo", cache.read_text(encoding="utf-8"))
            self.assertEqual(cache.stat().st_mode & 0o777, 0o600)

    def test_the_lists_come_from_the_vaults_settings_and_bad_ones_stop_only_the_ledger(
        self,
    ) -> None:
        settings = {
            "expense_categories": ["食費"],
            "payment_methods": ["現金"],
            "income_categories": ["給料"],
        }
        v = vault(**{vault_ask.SETTINGS: json.dumps(settings)})
        self.assertEqual(vault_ask.load(v).lists.income, ("給料",))
        v.put(vault_ask.SETTINGS, "{")
        ctx = vault_ask.load(v)
        self.assertIsNone(ctx.lists)
        self.assertEqual(ctx.tasks[0].title, "牛乳を買う")
        self.assertIn(vault_ask.NO_LEDGER, vault_ask.rules(ctx))
        self.assertIn("1. 牛乳を買う", vault_ask.rules(ctx))
        before = dict(v.files)
        spent = {"kind": "ledger_expense", "amount": 500, "cat": "食費", "pay": "現金"}
        refused = vault_ask.apply([spent], ctx, v, NOW, "x")
        self.assertEqual((refused.outcome, refused.text), ("failed", vault_ask.NO_LEDGER))
        self.assertEqual(v.files, before)
        done = vault_ask.apply([{"kind": "task_done", "task": 1}], ctx, v, NOW, "x")
        self.assertEqual(done.outcome, "done")

    def test_the_rules_name_the_tasks_by_number_and_say_when_the_vault_is_not_set(self) -> None:
        text = vault_ask.rules(vault_ask.load(vault()))
        self.assertIn("1. 牛乳を買う〔2026-12-23〕", text)
        self.assertIn("2. 論文の図〔期限なし〕", text)
        self.assertIn("クレカ", text)
        self.assertIn(vault_ask.NOT_SET, vault_ask.rules(None))


class ApplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.v = vault()
        self.ctx = vault_ask.load(self.v)

    def run_ops(self, *ops: dict[str, Any], text: str = "入れました") -> vault_ask.Outcome:
        return vault_ask.apply(list(ops), self.ctx, self.v, NOW, text)

    def test_a_task_is_created_in_the_plugins_form_and_can_be_undone(self) -> None:
        done = self.run_ops({"kind": "task_create", "title": "歯医者に電話", "due": "2026-12-24"})
        path = "02-Task/2026/12/20261222-100005-123-歯医者に電話.md"
        self.assertEqual((done.outcome, done.text), ("done", "入れました"))
        self.assertEqual(done.actions[0]["kind"], "task_create")
        self.assertEqual(done.actions[0]["target"], path)
        self.assertEqual(
            self.v.text(path),
            vault_tasks.build_task("歯医者に電話", "2026-12-22", TEMPLATE, None, "2026-12-24"),
        )
        self.assertEqual(vault_ask.undo(done.actions, self.v).outcome, "undone")
        self.assertNotIn(path, self.v.files)

    def test_a_task_without_a_date_is_a_backlog_task(self) -> None:
        done = self.run_ops({"kind": "task_create", "title": "図を直す"})
        read = vault_tasks.read_task(self.v.text(done.actions[0]["target"]))
        self.assertTrue(read is not None and read.backlog and read.due is None)
        self.assertIn("期限なし", done.actions[0]["summary"])

    def test_a_created_task_that_was_edited_since_is_not_deleted(self) -> None:
        done = self.run_ops({"kind": "task_create", "title": "歯医者に電話"})
        path = done.actions[0]["target"]
        self.v.put(path, self.v.text(path) + "memo\n")
        undone = vault_ask.undo(done.actions, self.v)
        self.assertEqual(undone.outcome, "undo_failed")
        self.assertIn("Obsidian で直してください", undone.text)
        self.assertIn(path, self.v.files)

    def test_a_new_due_date_changes_only_the_dates_and_undo_puts_them_back(self) -> None:
        was = self.v.text(PAPER)
        done = self.run_ops({"kind": "task_dates", "task": 2, "due": "2026-12-25"})
        self.assertEqual(done.actions[0]["kind"], "task_update")
        read = vault_tasks.read_task(self.v.text(PAPER))
        self.assertTrue(read is not None and read.due == "2026-12-25" and not read.backlog)
        self.assertEqual(vault_ask.undo(done.actions, self.v).outcome, "undone")
        self.assertEqual(self.v.text(PAPER), was)

    def test_a_start_after_the_new_due_date_is_dropped(self) -> None:
        self.v.put(MILK, task("牛乳を買う", "2026-12-23", "2026-12-22"))
        self.run_ops({"kind": "task_dates", "task": 1, "due": "2026-12-21"})
        read = vault_tasks.read_task(self.v.text(MILK))
        self.assertTrue(read is not None and read.start is None and read.due == "2026-12-21")

    def test_done_sets_status_and_date_and_undo_restores_them(self) -> None:
        was = self.v.text(MILK)
        done = self.run_ops({"kind": "task_done", "task": 1})
        read = vault_tasks.read_task(self.v.text(MILK))
        self.assertTrue(read is not None and read.status == "done")
        self.assertEqual(read.completed, "2026-12-22")
        self.assertEqual(vault_ask.undo(done.actions, self.v).outcome, "undone")
        self.assertEqual(self.v.text(MILK), was)

    def test_a_change_made_on_a_device_since_is_not_undone(self) -> None:
        done = self.run_ops({"kind": "task_done", "task": 1})
        self.v.put(
            MILK, vault_tasks.restore(self.v.text(MILK), {"status": "doing", "completed": None})
        )
        undone = vault_ask.undo(done.actions, self.v)
        self.assertEqual(undone.outcome, "undo_failed")
        read = vault_tasks.read_task(self.v.text(MILK))
        self.assertTrue(read is not None and read.status == "doing")

    def test_a_write_from_a_device_in_between_is_kept(self) -> None:
        def device() -> None:
            self.v.put(MILK, self.v.text(MILK) + "written on the phone\n")

        self.v.before_replace = device
        done = self.run_ops({"kind": "task_done", "task": 1})
        self.assertEqual(done.outcome, "done")
        self.assertIn("written on the phone", self.v.text(MILK))
        self.assertIn("status: done", self.v.text(MILK))

    def test_an_expense_goes_under_its_heading_and_undo_removes_only_that_line(self) -> None:
        was = self.v.text(NOTE)
        op = {"kind": "ledger_expense", "amount": 850, "cat": "食費", "pay": "クレカ", "memo": "昼"}
        done = self.run_ops(op)
        line = "- [date:: 2026-12-22] [cat:: 食費] [pay:: クレカ] [expense:: 850] [memo:: 昼]"
        self.assertEqual(
            self.v.text(NOTE), f"# 今月の支出\n- old\n{line}\n\n# 今月の収入\n\n# 今月の勤務\n"
        )
        self.assertEqual(done.actions[0]["kind"], "ledger_add")
        self.assertEqual(vault_ask.undo(done.actions, self.v).outcome, "undone")
        self.assertEqual(self.v.text(NOTE), was)

    def test_an_income_goes_under_the_income_heading(self) -> None:
        self.run_ops({"kind": "ledger_income", "amount": 30000, "cat": "アルバイト"})
        self.assertIn(
            "# 今月の収入\n- [date:: 2026-12-22] [cat:: アルバイト] [income:: 30000] [memo:: ]\n",
            self.v.text(NOTE),
        )

    def test_a_missing_monthly_note_is_made_from_the_vaults_template(self) -> None:
        op = {
            "kind": "ledger_expense",
            "amount": 1,
            "cat": "食費",
            "pay": "現金",
            "date": "2027-01-03",
        }
        self.assertEqual(self.run_ops(op).outcome, "done")
        made = self.v.text("01-MonthlyNote/2027/2027-01.md")
        self.assertIn('target_month: "2027-01"', made)
        self.assertIn("# 今月の支出\n- [date:: 2027-01-03]", made)

    def test_a_template_with_other_templater_code_is_not_used(self) -> None:
        self.v.put(vault_ask.MONTHLY_TEMPLATE, "<% tp.date.now() %>\n# 今月の支出\n")
        op = {
            "kind": "ledger_expense",
            "amount": 1,
            "cat": "食費",
            "pay": "現金",
            "date": "2027-01-03",
        }
        done = self.run_ops(op)
        self.assertEqual(done.outcome, "failed")
        self.assertNotIn("01-MonthlyNote/2027/2027-01.md", self.v.files)

    def test_a_ledger_line_that_was_edited_since_is_not_removed(self) -> None:
        op = {"kind": "ledger_expense", "amount": 850, "cat": "食費", "pay": "クレカ"}
        done = self.run_ops(op)
        self.v.put(NOTE, self.v.text(NOTE).replace("850", "900"))
        self.assertEqual(vault_ask.undo(done.actions, self.v).outcome, "undo_failed")
        self.assertIn("900", self.v.text(NOTE))

    def test_what_cannot_be_checked_is_not_written(self) -> None:
        before = dict(self.v.files)
        bad: list[list[dict[str, Any]]] = [
            [{"kind": "task_dates", "task": 3, "due": "2026-12-25"}],
            [{"kind": "task_dates", "task": 0, "due": "2026-12-25"}],
            [{"kind": "task_dates", "task": 1}],
            [{"kind": "task_create", "title": " "}],
            [{"kind": "task_create", "title": "x", "due": "2026-02-30"}],
            [{"kind": "task_create", "title": "x", "start": "2026-12-25", "due": "2026-12-24"}],
            [{"kind": "ledger_expense", "amount": 850, "cat": "おやつ", "pay": "クレカ"}],
            [{"kind": "ledger_expense", "amount": 850, "cat": "食費"}],
            [{"kind": "ledger_expense", "amount": 850, "cat": "食費", "pay": "ツケ"}],
            [{"kind": "ledger_expense", "amount": 0, "cat": "食費", "pay": "現金"}],
            [{"kind": "ledger_income", "amount": "3万", "cat": "アルバイト"}],
            [
                {
                    "kind": "ledger_expense",
                    "amount": 1,
                    "cat": "食費",
                    "pay": "現金",
                    "date": "12/22",
                }
            ],
            [{"kind": "task_delete", "task": 1}],
            [{"kind": "task_done", "task": 1}] * 3,
            [],
        ]
        for ops in bad:
            with self.subTest(ops=ops):
                done = vault_ask.apply(ops, self.ctx, self.v, NOW, "入れました")
                self.assertEqual((done.outcome, done.actions), ("failed", ()))
                self.assertNotEqual(done.text, "入れました")
                self.assertEqual(self.v.files, before)

    def test_a_second_wish_that_cannot_be_checked_stops_the_first_one_too(self) -> None:
        before = dict(self.v.files)
        for second in (
            {"kind": "task_dates", "task": 9, "due": "2026-12-25"},
            {"kind": "ledger_expense", "amount": 850, "cat": "おやつ", "pay": "クレカ"},
        ):
            done = self.run_ops({"kind": "task_create", "title": "x"}, second)
            self.assertEqual((done.outcome, done.actions), ("failed", ()))
            self.assertEqual(self.v.files, before)

    def test_a_failure_after_a_write_keeps_what_was_written_so_that_it_can_be_undone(self) -> None:
        del self.v.files[vault_ask.TASK_TEMPLATE]
        done = self.run_ops({"kind": "task_done", "task": 1}, {"kind": "task_create", "title": "x"})
        self.assertEqual(done.outcome, "done")
        self.assertEqual([a["kind"] for a in done.actions], ["task_done"])
        self.assertIn("途中で失敗しました", done.text)
        self.assertEqual(vault_ask.undo(done.actions, self.v).outcome, "undone")

    def test_an_unexpected_error_after_a_write_keeps_the_record_too(self) -> None:
        with mock.patch.object(vault_ask, "_ledger", side_effect=AssertionError("boom")):
            done = self.run_ops(
                {"kind": "task_done", "task": 1},
                {"kind": "ledger_expense", "amount": 1, "cat": "食費", "pay": "現金"},
            )
        self.assertEqual((done.outcome, len(done.actions)), ("done", 1))
        self.assertNotIn("boom", done.text)

    def test_a_write_whose_new_version_cannot_be_read_still_counts_and_can_be_undone(self) -> None:
        real_create, real_replace = self.v.create, self.v.replace

        def create(path: str, data: bytes) -> str:
            real_create(path, data)
            raise Unconfirmed("written")

        def replace(path: str, data: bytes, etag: str) -> str:
            real_replace(path, data, etag)
            raise Unconfirmed("written")

        with mock.patch.multiple(self.v, create=create, replace=replace):
            done = self.run_ops(
                {"kind": "task_create", "title": "x"},
                {"kind": "ledger_expense", "amount": 1, "cat": "食費", "pay": "現金"},
            )
        self.assertEqual((done.outcome, len(done.actions)), ("done", 2))
        self.assertEqual(self.v.text(NOTE).count("[expense:: 1]"), 1)
        self.assertEqual(vault_ask.undo(done.actions, self.v).outcome, "undone")
        self.assertNotIn(done.actions[0]["target"], self.v.files)
        self.assertNotIn("[expense:: 1]", self.v.text(NOTE))

    def test_values_out_of_range_are_not_written(self) -> None:
        before = dict(self.v.files)
        for op in (
            {"kind": "task_create", "title": "あ" * 61},
            {"kind": "task_create", "title": "x", "due": "9999-12-31"},
            {"kind": "task_create", "title": "x", "due": "２０２６-12-25"},
            {"kind": "task_create", "title": "x", "start": "2026-12-25"},
            {"kind": "ledger_expense", "amount": 10**30, "cat": "食費", "pay": "現金"},
            {
                "kind": "ledger_expense",
                "amount": 1,
                "cat": "食費",
                "pay": "現金",
                "date": "2028-01-01",
            },
            {"kind": "ledger_expense", "amount": True, "cat": "食費", "pay": "現金"},
        ):
            with self.subTest(op=op):
                done = self.run_ops(op)
                self.assertEqual(done.outcome, "failed")
                self.assertIn("何もしていません", done.text)
                self.assertTrue(all(ord(c) > 127 or not c.isalpha() for c in done.text), done.text)
                self.assertEqual(self.v.files, before)

    def test_an_undo_while_the_vault_is_down_changes_nothing_and_says_so(self) -> None:
        done = self.run_ops({"kind": "task_done", "task": 1})
        self.v.fail = True
        undone = vault_ask.undo(done.actions, self.v)
        self.assertEqual(undone.outcome, "undo_failed")
        self.assertIn("同期先に書けませんでした", undone.text)

    def test_an_unreachable_vault_is_a_failure_that_says_so(self) -> None:
        self.v.fail = True
        done = self.run_ops({"kind": "task_done", "task": 1})
        self.assertEqual((done.outcome, done.text), ("failed", vault_ask.NO_VAULT))

    def test_nothing_is_written_outside_the_two_folders(self) -> None:
        self.run_ops(
            {"kind": "task_create", "title": "../../98-System/x"},
            {"kind": "ledger_expense", "amount": 1, "cat": "食費", "pay": "現金"},
        )
        for path in self.v.files:
            if path not in (vault_ask.TASK_TEMPLATE, vault_ask.MONTHLY_TEMPLATE):
                self.assertTrue(path.startswith(("02-Task/", "01-MonthlyNote/")), path)

    def test_the_same_title_in_the_same_millisecond_gets_a_suffix(self) -> None:
        a = self.run_ops({"kind": "task_create", "title": "x"})
        b = self.run_ops({"kind": "task_create", "title": "x"})
        self.assertTrue(b.actions[0]["target"].endswith("-x-2.md"))
        self.assertNotEqual(a.actions[0]["target"], b.actions[0]["target"])


def session(answer: dict[str, Any], *events: dict[str, Any]) -> Session:
    init = {"type": "system", "subtype": "init", "tools": [ask.LIST, ask.CREATE, ask.UPDATE]}
    result = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "structured_output": answer,
    }
    return Session((init, *events, result))


def calendar_write() -> list[dict[str, Any]]:
    given = {
        "summary": "歯医者",
        "startTime": "2026-12-29T15:00:00",
        "endTime": "2026-12-29T16:00:00",
    }
    use = {"type": "tool_use", "id": "c1", "name": ask.CREATE, "input": given}
    back = {"type": "tool_result", "tool_use_id": "c1", "content": json.dumps({"id": "ev9"})}
    return [
        {"type": "assistant", "message": {"content": [use]}},
        {"type": "user", "message": {"content": [back]}},
    ]


ITEM = {"id": 7, "state": "requested", "events": [{"type": "asked", "body": "牛乳は終わった"}]}
ENV = {
    "SAYORI_VAULT_URL": "https://dav.test/v",
    "SAYORI_VAULT_USER": "u",
    "SAYORI_VAULT_PASSWORD": "p",
}


class AskTest(unittest.TestCase):
    def ask(self, answer: dict[str, Any], *events: dict[str, Any], v: Any, env: Any = ENV) -> Any:
        s = session(answer, *events)
        with (
            mock.patch.object(ask.claude_cli, "run", return_value=s) as run,
            mock.patch.object(vault_ask, "connect", return_value=v),
        ):
            result = ask.handle_requested(ITEM, env, NOW)
        self.prompt = run.call_args.args[0]
        return result

    def test_the_prompt_lists_the_tasks_and_the_wish_is_carried_out(self) -> None:
        v = vault()
        wish = [{"kind": "task_done", "task": 1}]
        result = self.ask({"outcome": "done", "text": "終わりにしました", "vault": wish}, v=v)
        self.assertIn("1. 牛乳を買う", self.prompt)
        self.assertEqual((result.outcome, result.text), ("done", "終わりにしました"))
        self.assertEqual(result.actions[0]["kind"], "task_done")
        self.assertIn("status: done", v.text(MILK))

    def test_done_without_a_wish_and_without_a_calendar_write_is_still_a_failure(self) -> None:
        result = self.ask({"outcome": "done", "text": "入れました"}, v=vault())
        self.assertEqual(result.outcome, "failed")

    def test_without_settings_the_calendar_still_works_and_the_vault_is_refused(self) -> None:
        result = self.ask({"outcome": "done", "text": "入れました"}, *calendar_write(), v=None)
        self.assertEqual(result.outcome, "done")
        self.assertIn(vault_ask.NOT_SET, self.prompt)
        wish = [{"kind": "task_create", "title": "x"}]
        result = self.ask({"outcome": "done", "text": "入れました", "vault": wish}, v=None)
        self.assertEqual((result.outcome, result.text), ("failed", vault_ask.NOT_SET))

    def test_an_unreachable_vault_does_not_stop_the_calendar(self) -> None:
        v = vault()
        v.fail = True
        result = self.ask({"outcome": "done", "text": "入れました"}, *calendar_write(), v=v)
        self.assertEqual(result.outcome, "done")
        self.assertIn(vault_ask.NO_VAULT, self.prompt)

    def test_a_calendar_write_and_a_wish_together_leave_the_vault_alone(self) -> None:
        v = vault()
        before = dict(v.files)
        wish = [{"kind": "task_done", "task": 1}]
        answer = {"outcome": "done", "text": "入れました", "vault": wish}
        result = self.ask(answer, *calendar_write(), v=v)
        self.assertEqual([a["kind"] for a in result.actions], ["calendar_create"])
        self.assertIn(vault_ask.SPLIT, result.text)
        self.assertEqual(v.files, before)

    def test_a_wish_with_another_outcome_is_ignored(self) -> None:
        v = vault()
        before = dict(v.files)
        wish = [{"kind": "task_done", "task": 1}]
        result = self.ask({"outcome": "needs_answer", "text": "どれですか", "vault": wish}, v=v)
        self.assertEqual(result.outcome, "needs_answer")
        self.assertEqual(v.files, before)

    def test_undo_of_vault_actions_uses_no_model(self) -> None:
        v = vault()
        done = vault_ask.apply([{"kind": "task_done", "task": 1}], vault_ask.load(v), v, NOW, "x")
        item = {"id": 7, "actions": [dict(a, state="done") for a in done.actions]}
        with (
            mock.patch.object(ask.claude_cli, "run", side_effect=AssertionError) as run,
            mock.patch.object(vault_ask, "connect", return_value=v),
        ):
            result = ask.handle_undo(item, ENV)
        self.assertEqual(result.outcome, "undone")
        run.assert_not_called()
        self.assertIn("status: todo", v.text(MILK))

    def test_connect_needs_all_three_settings(self) -> None:
        self.assertIsNone(vault_ask.connect({"SAYORI_VAULT_URL": "https://dav.test/v"}))
        self.assertIsNotNone(vault_ask.connect(ENV))
