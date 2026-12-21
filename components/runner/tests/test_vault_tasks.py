"""The task files of the vault: the plugin's exact shape, and edits that touch only their lines."""

import ast
import sys
import unicodedata
import unittest
from datetime import UTC, datetime
from pathlib import Path

from sayori_runner import vault_tasks
from sayori_runner.vault_tasks import (
    Task,
    build_task,
    read_task,
    restore,
    set_dates,
    set_done,
    task_path,
)

TEMPLATE = "\n".join(
    [
        "---",
        "type: task",
        "title:",
        "status: todo",
        "---",
        "```meta-bind-embed",
        "[[98-System/02-embed/00-meta/task-note-meta|task-note-meta]]",
        "```",
        "# __TITLE__",
        "## Memo",
        "",
        "## Dependency",
        "```core-task-dependencies",
        "```",
    ]
)

EXPECTED = "\n".join(
    [
        "---",
        "type: task",
        'title: "牛乳を買う"',
        'source: "[[00-DailyNote/2026/12/2026-12-22|2026-12-22]]"',
        "created: 2026-12-22",
        "completed:",
        "start: ",
        "due: 2026-12-23",
        "workspace: ",
        "project: ",
        "status: todo",
        "priority: ",
        "triaged: true",
        "backlog: false",
        "depends_on: []",
        "---",
        "```meta-bind-embed",
        "[[98-System/02-embed/00-meta/task-note-meta|task-note-meta]]",
        "```",
        "# 牛乳を買う",
        "## Memo",
        "",
        "## Dependency",
        "```core-task-dependencies",
        "```",
    ]
)


def task(**kwargs: str | None) -> str:
    return build_task("牛乳を買う", "2026-12-22", TEMPLATE, **kwargs)


def changed_lines(before: str, after: str) -> set[str]:
    """Keys of the lines that differ; the two texts must have the same number of lines."""
    a, b = before.splitlines(), after.splitlines()
    assert len(a) == len(b)
    return {x.partition(":")[0] for x, y in zip(a, b, strict=True) if x != y}


class TaskPathTest(unittest.TestCase):
    def test_japan_time_with_milliseconds(self) -> None:
        now = datetime(2026, 12, 22, 23, 30, 5, 123456, tzinfo=UTC)
        self.assertEqual(
            task_path("牛乳を買う", now), "02-Task/2026/12/20261223-083005-123-牛乳を買う.md"
        )

    def test_name_rules(self) -> None:
        now = datetime(2026, 12, 22, 23, 30, 5, 123000, tzinfo=UTC)
        prefix = "02-Task/2026/12/20261223-083005-123-"
        cases = {
            'a/b:c*?"<>|#^[]d': "a-b-c-d",
            "..x   y  ": "x y",
            "あ" * 150: "あ" * 100,
            "///": "-",
            "": "Task",
            unicodedata.normalize("NFD", "が"): "が",
        }
        for title, name in cases.items():
            with self.subTest(title=title):
                path = task_path(title, now)
                self.assertEqual(path, f"{prefix}{name}.md")
        nfd = task_path(unicodedata.normalize("NFD", "が"), now)
        self.assertEqual(len(nfd), len(prefix) + len("が.md"))

    def test_naive_time_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            task_path("x", datetime(2026, 12, 22))


class BuildTaskTest(unittest.TestCase):
    def test_exact_shape(self) -> None:
        self.assertEqual(task(due="2026-12-23"), EXPECTED)

    def test_crlf_template(self) -> None:
        self.assertEqual(
            build_task(
                "牛乳を買う", "2026-12-22", TEMPLATE.replace("\n", "\r\n"), due="2026-12-23"
            ),
            EXPECTED,
        )

    def test_without_due(self) -> None:
        lines = task().split("\n")
        self.assertIn("start: ", lines)
        self.assertIn("due: ", lines)
        self.assertIn("backlog: true", lines)
        self.assertNotIn("backlog: false", lines)

    def test_start_and_due(self) -> None:
        lines = task(start="2026-12-20", due="2026-12-23").split("\n")
        self.assertIn("start: 2026-12-20", lines)
        self.assertIn("due: 2026-12-23", lines)

    def test_title_with_quote_and_backslash(self) -> None:
        title = 'say "hi" \\ back'
        text = build_task(title, "2026-12-22", TEMPLATE)
        self.assertIn('title: "say \\"hi\\" \\\\ back"', text.split("\n"))
        parsed = read_task(text)
        assert parsed is not None
        self.assertEqual(parsed.title, title)

    def test_refused(self) -> None:
        cases = [
            ("x", {"start": "2026-12-24", "due": "2026-12-23"}),
            ("x", {"start": "2026-12-20"}),
            ("x", {"due": "2026-02-30"}),
            ("   ", {}),
            ("", {}),
            ("a\nb", {}),
            ("a\r\nb", {}),
        ]
        for title, dates in cases:
            with self.subTest(title=title, dates=dates), self.assertRaises(ValueError):
                build_task(title, "2026-12-22", TEMPLATE, **dates)
        with self.assertRaises(ValueError):
            build_task("x", "2026-02-30", TEMPLATE)


class ReadTaskTest(unittest.TestCase):
    def test_reads_built_task(self) -> None:
        self.assertEqual(
            read_task(task(start="2026-12-20", due="2026-12-23")),
            Task("牛乳を買う", "todo", "2026-12-20", "2026-12-23", None, False),
        )
        self.assertEqual(read_task(task()), Task("牛乳を買う", "todo", None, None, None, True))

    def test_crlf(self) -> None:
        text = task(due="2026-12-23").replace("\n", "\r\n")
        self.assertEqual(
            read_task(text), Task("牛乳を買う", "todo", None, "2026-12-23", None, False)
        )

    def test_not_a_task(self) -> None:
        texts = [
            task().replace("type: task", "type: task-pack", 1),
            "# just a note\n",
            "",
            "---\ntype: task\ntitle: x\n",
        ]
        for text in texts:
            with self.subTest(text=text[:30]):
                self.assertIsNone(read_task(text))

    def test_quoted_value_not_json(self) -> None:
        text = '---\ntype: task\ntitle: "a\\q"\nstatus:  todo \nbacklog: yes\n---\n'
        self.assertEqual(read_task(text), Task("a\\q", "todo", None, None, None, False))


class SetDatesTest(unittest.TestCase):
    def test_only_date_lines_change(self) -> None:
        before = task()
        after = set_dates(before, "2026-12-20", "2026-12-23")
        self.assertEqual(changed_lines(before, after), {"start", "due", "backlog"})
        self.assertIn("start: 2026-12-20", after.split("\n"))
        self.assertIn("due: 2026-12-23", after.split("\n"))
        self.assertIn("backlog: false", after.split("\n"))
        self.assertEqual(after.split("---", 2)[2], before.split("---", 2)[2])

    def test_crlf_and_final_newline_kept(self) -> None:
        for ending in ("", "\r\n"):
            with self.subTest(ending=ending):
                before = task().replace("\n", "\r\n") + ending
                after = set_dates(before, None, "2026-12-23")
                self.assertEqual(after.count("\r\n"), before.count("\r\n"))
                self.assertNotIn("\n", after.replace("\r\n", ""))
                self.assertEqual(after.endswith("\r\n"), bool(ending))
                self.assertEqual(changed_lines(before, after), {"due", "backlog"})
        before = task() + "\n"
        self.assertTrue(set_dates(before, None, "2026-12-23").endswith("```\n"))

    def test_remove_due(self) -> None:
        before = task(start="2026-12-20", due="2026-12-23")
        after = set_dates(before, None, None)
        self.assertEqual(after, task())
        self.assertIn("backlog: true", after.split("\n"))

    def test_refused(self) -> None:
        text = task()
        for start, due in [
            ("2026-12-24", "2026-12-23"),
            ("2026-12-20", None),
            (None, "2026-02-30"),
            (None, "12/23"),
        ]:
            with self.subTest(start=start, due=due), self.assertRaises(ValueError):
                set_dates(text, start, due)


class SetDoneTest(unittest.TestCase):
    def test_done_and_completed(self) -> None:
        before = task(due="2026-12-23")
        after = set_done(before, "2026-12-22")
        self.assertEqual(changed_lines(before, after), {"status", "completed"})
        self.assertIn("status: done", after.split("\n"))
        self.assertIn("completed: 2026-12-22", after.split("\n"))
        self.assertEqual(after.split("---", 2)[2], before.split("---", 2)[2])

    def test_keeps_existing_completed(self) -> None:
        before = task().replace("completed:", "completed: 2026-12-01")
        after = set_done(before, "2026-12-22")
        self.assertIn("completed: 2026-12-01", after.split("\n"))
        self.assertEqual(changed_lines(before, after), {"status"})

    def test_restore_gives_back_the_same_text(self) -> None:
        for before in (
            task(due="2026-12-23"),
            task(due="2026-12-23").replace("\n", "\r\n") + "\r\n",
        ):
            with self.subTest(crlf="\r\n" in before):
                done = set_done(before, "2026-12-22")
                self.assertNotEqual(done, before)
                self.assertEqual(restore(done, {"status": "todo", "completed": None}), before)

    def test_restore_dates_and_backlog(self) -> None:
        before = task()
        moved = set_dates(before, "2026-12-20", "2026-12-23")
        back = restore(moved, {"start": None, "due": None, "backlog": True})
        self.assertEqual(back, before)

    def test_restore_unknown_field(self) -> None:
        with self.assertRaises(ValueError):
            restore(task(), {"title": "x"})  # type: ignore[dict-item]


class RefusedTextTest(unittest.TestCase):
    def test_missing_due_line_or_not_a_task(self) -> None:
        no_due = "\n".join(line for line in task().split("\n") if not line.startswith("due:"))
        texts = {
            "no due line": no_due,
            "task-pack": task().replace("type: task", "type: task-pack", 1),
            "no frontmatter": "# note\n",
        }
        calls = {
            "set_dates": lambda t: set_dates(t, None, "2026-12-23"),
            "set_done": lambda t: set_done(t, "2026-12-22"),
            "restore": lambda t: restore(t, {"status": "todo"}),
        }
        for text_name, text in texts.items():
            for call_name, call in calls.items():
                with self.subTest(text=text_name, call=call_name), self.assertRaises(ValueError):
                    call(text)


class PureModuleTest(unittest.TestCase):
    def test_imports_only_the_standard_library_and_no_io(self) -> None:
        path = Path(vault_tasks.__file__)
        source = path.read_text(encoding="utf-8")
        names: set[str] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                names.add((node.module or "").split(".")[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, {"open", "exec", "eval", "__import__"})
        self.assertLessEqual(names, set(sys.stdlib_module_names))
        self.assertEqual(
            names & {"socket", "urllib", "http", "subprocess", "os", "pathlib", "io", "shutil"},
            set(),
        )


if __name__ == "__main__":
    unittest.main()
