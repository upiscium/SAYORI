"""家計簿: lines in the plugin's format, put into and taken out of the monthly note's sections."""

import ast
import json
import unittest
from pathlib import Path

from sayori_runner import vault_ledger
from sayori_runner.vault_ledger import (
    EXPENSE_HEADING,
    INCOME_HEADING,
    add_line,
    expense_line,
    income_line,
    load_lists,
    monthly_path,
    new_monthly_note,
    remove_line,
)

NOTE = "# 今月の支出\n- A\n\n# 今月の収入\n\n# 今月の勤務"
DEFAULTS = {
    "expense_categories": [
        "食費",
        "日用品",
        "交通",
        "学業",
        "書籍",
        "研究",
        "開発",
        "サーバ",
        "ガジェット",
        "サブスク",
        "医療",
        "衣服",
        "交際",
        "娯楽",
        "固定費",
        "その他",
    ],
    "payment_methods": ["現金", "クレカ", "PayPay", "Suica", "銀行", "その他"],
    "income_categories": [
        "アルバイト",
        "奨学金",
        "仕送り",
        "臨時収入",
        "返金",
        "売却",
        "ポイント",
        "その他",
    ],
}
SETTINGS = {
    "expense_categories": ["食費", "本"],
    "payment_methods": ["現金"],
    "income_categories": ["給与"],
}


class LineTest(unittest.TestCase):
    def test_expense_and_income_lines(self) -> None:
        self.assertEqual(
            expense_line("2026-12-22", "食費", "クレカ", 850, "昼"),
            "- [date:: 2026-12-22] [cat:: 食費] [pay:: クレカ] [expense:: 850] [memo:: 昼]",
        )
        self.assertEqual(
            income_line("2026-12-22", "アルバイト", 30000),
            "- [date:: 2026-12-22] [cat:: アルバイト] [income:: 30000] [memo:: ]",
        )

    def test_memo_is_one_line_without_brackets(self) -> None:
        line = expense_line("2026-12-22", "食費", "現金", 1, " a[b]\nc\r\nd\re ")
        self.assertTrue(line.endswith("[memo:: a［b］ c d e]"), line)
        line = expense_line("2026-12-22", "食費", "現金", 1, "a[b]\nc")
        self.assertTrue(line.endswith("[memo:: a［b］ c]"), line)

    def test_names_are_stripped(self) -> None:
        line = expense_line("2026-12-22", " 食費 ", " 現金 ", 1)
        self.assertIn("[cat:: 食費] [pay:: 現金]", line)

    def test_bad_values_are_rejected(self) -> None:
        for amount in (0, -1, 1.5, True):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                expense_line("2026-12-22", "食費", "現金", amount)
        for date in ("2026-02-30", "2026-1-01", "20261222", ""):
            with self.subTest(date=date), self.assertRaises(ValueError):
                expense_line(date, "食費", "現金", 1)
        for cat in ("", "  ", "あ" * 41, "食[費", "食]費", "食\n費", "食\x00費"):
            with self.subTest(cat=cat), self.assertRaises(ValueError):
                expense_line("2026-12-22", cat, "現金", 1)
            with self.subTest(pay=cat), self.assertRaises(ValueError):
                expense_line("2026-12-22", "食費", cat, 1)
            with self.subTest(income_cat=cat), self.assertRaises(ValueError):
                income_line("2026-12-22", cat, 1)
        self.assertIn("[cat:: " + "あ" * 40 + "]", expense_line("2026-12-22", "あ" * 40, "現金", 1))
        with self.assertRaises(ValueError):
            income_line("2026-02-30", "給与", 1)
        with self.assertRaises(ValueError):
            income_line("2026-12-22", "給与", 0)


class PathTest(unittest.TestCase):
    def test_monthly_path(self) -> None:
        self.assertEqual(monthly_path("2026-12-22"), "01-MonthlyNote/2026/2026-12.md")

    def test_bad_date(self) -> None:
        for date in ("2026-02-30", "2026-13-01", "2026-12"):
            with self.subTest(date=date), self.assertRaises(ValueError):
                monthly_path(date)


class AddLineTest(unittest.TestCase):
    def test_adds_at_the_end_of_the_section(self) -> None:
        self.assertEqual(
            add_line(NOTE, EXPENSE_HEADING, "- B"),
            "# 今月の支出\n- A\n- B\n\n# 今月の収入\n\n# 今月の勤務",
        )
        self.assertEqual(
            add_line(NOTE, INCOME_HEADING, "- C"),
            "# 今月の支出\n- A\n\n# 今月の収入\n- C\n\n# 今月の勤務",
        )

    def test_crlf(self) -> None:
        crlf = NOTE.replace("\n", "\r\n")
        self.assertEqual(
            add_line(crlf, EXPENSE_HEADING, "- B"),
            "# 今月の支出\r\n- A\r\n- B\r\n\r\n# 今月の収入\r\n\r\n# 今月の勤務",
        )
        self.assertEqual(
            add_line(crlf, INCOME_HEADING, "- C"),
            "# 今月の支出\r\n- A\r\n\r\n# 今月の収入\r\n- C\r\n\r\n# 今月の勤務",
        )

    def test_mixed_line_endings_keep_the_other_lines(self) -> None:
        text = "x\n# 今月の支出\r\n- A\n\n# 次\n"
        self.assertEqual(
            add_line(text, EXPENSE_HEADING, "- B"), "x\n# 今月の支出\r\n- A\n- B\r\n\n# 次\n"
        )

    def test_section_at_the_end_of_the_text(self) -> None:
        self.assertEqual(
            add_line("# 今月の支出\n- A\n", EXPENSE_HEADING, "- B"), "# 今月の支出\n- A\n- B\n"
        )
        self.assertEqual(
            add_line("# 今月の支出\n- A", EXPENSE_HEADING, "- B"), "# 今月の支出\n- A\n- B"
        )
        self.assertEqual(add_line("# 今月の支出", EXPENSE_HEADING, "- B"), "# 今月の支出\n- B")

    def test_first_heading_and_any_heading_level_ends_the_section(self) -> None:
        text = "  # 今月の支出  \n- A\n### 小\n- x\n# 今月の支出\n"
        self.assertEqual(
            add_line(text, EXPENSE_HEADING, "- B"),
            "  # 今月の支出  \n- A\n- B\n### 小\n- x\n# 今月の支出\n",
        )
        # "#タグ" is not a heading.
        self.assertEqual(
            add_line("# 今月の支出\n#タグ\n", EXPENSE_HEADING, "- B"), "# 今月の支出\n#タグ\n- B\n"
        )

    def test_without_the_heading(self) -> None:
        self.assertEqual(add_line("abc\n\n", EXPENSE_HEADING, "- B"), "abc\n\n# 今月の支出\n- B\n")
        self.assertEqual(add_line("", EXPENSE_HEADING, "- B"), "# 今月の支出\n- B\n")
        self.assertEqual(add_line("abc", INCOME_HEADING, "- C"), "abc\n\n# 今月の収入\n- C\n")
        self.assertEqual(
            add_line("abc\r\n", EXPENSE_HEADING, "- B"), "abc\r\n\r\n# 今月の支出\r\n- B\r\n"
        )


class RemoveLineTest(unittest.TestCase):
    def test_remove_undoes_add(self) -> None:
        texts = [
            NOTE,
            NOTE + "\n",
            "# 今月の支出\n- A",
            "# 今月の支出",
            "# 今月の支出\n",
            "前\n# 今月の収入\n- X\n\n\n# 今月の支出\n\n",
        ]
        for text in texts:
            for newline_text in (text, text.replace("\n", "\r\n")):
                for heading, line in ((EXPENSE_HEADING, "- B"), (INCOME_HEADING, "- C")):
                    with self.subTest(text=newline_text, heading=heading):
                        added = add_line(newline_text, heading, line)
                        if heading not in newline_text:
                            continue
                        self.assertNotEqual(added, newline_text)
                        self.assertEqual(remove_line(added, heading, line), newline_text)

    def test_empty_and_filled_sections_both_ways(self) -> None:
        for newline in ("\n", "\r\n"):
            text = NOTE.replace("\n", newline)
            for heading in (EXPENSE_HEADING, INCOME_HEADING):  # filled, empty
                with self.subTest(newline=newline, heading=heading):
                    added = add_line(text, heading, "- Z")
                    self.assertEqual(remove_line(added, heading, "- Z"), text)

    def test_removes_only_the_last_copy(self) -> None:
        text = "# 今月の支出\n- B\n- A\n- B\n\n# 今月の収入\n"
        self.assertEqual(
            remove_line(text, EXPENSE_HEADING, "- B"), "# 今月の支出\n- B\n- A\n\n# 今月の収入\n"
        )

    def test_missing_line(self) -> None:
        self.assertIsNone(remove_line(NOTE, EXPENSE_HEADING, "- Z"))
        self.assertIsNone(remove_line(NOTE, EXPENSE_HEADING, "- A "))
        self.assertIsNone(remove_line(NOTE, INCOME_HEADING, "- A"))
        self.assertIsNone(remove_line("- A\n", EXPENSE_HEADING, "- A"))


class ListsTest(unittest.TestCase):
    def test_defaults(self) -> None:
        lists = load_lists(None)
        self.assertEqual(lists.expense, tuple(DEFAULTS["expense_categories"]))
        self.assertEqual(lists.payments, tuple(DEFAULTS["payment_methods"]))
        self.assertEqual(lists.income, tuple(DEFAULTS["income_categories"]))

    def test_settings(self) -> None:
        lists = load_lists(json.dumps(SETTINGS, ensure_ascii=False))
        self.assertEqual(lists.expense, ("食費", "本"))
        self.assertEqual(lists.payments, ("現金",))
        self.assertEqual(lists.income, ("給与",))

    def test_bad_settings(self) -> None:
        bad = [
            "not json",
            "[]",
            json.dumps(SETTINGS | {"expense_categories": []}),
            json.dumps(SETTINGS | {"expense_categories": ["a", "a"]}),
            json.dumps(SETTINGS | {"income_categories": ["a[b"]}),
            json.dumps(SETTINGS | {"payment_methods": ["a]"]}),
            json.dumps(SETTINGS | {"payment_methods": [""]}),
            json.dumps(SETTINGS | {"payment_methods": ["a" * 41]}),
            json.dumps(SETTINGS | {"payment_methods": ["a\tb"]}),
            json.dumps(SETTINGS | {"payment_methods": [1]}),
            json.dumps(SETTINGS | {"payment_methods": "現金"}),
            json.dumps(SETTINGS | {"payment_methods": [str(i) for i in range(101)]}),
            json.dumps({k: v for k, v in SETTINGS.items() if k != "payment_methods"}),
        ]
        for text in bad:
            with self.subTest(text=text), self.assertRaises(ValueError):
                load_lists(text)
        many = json.dumps(SETTINGS | {"payment_methods": [str(i) for i in range(100)]})
        self.assertEqual(len(load_lists(many).payments), 100)


class MonthlyNoteTest(unittest.TestCase):
    def test_fills_the_title(self) -> None:
        self.assertEqual(
            new_monthly_note('target_month: "<% tp.file.title %>"\n# 今月の支出\n', "2027-01"),
            'target_month: "2027-01"\n# 今月の支出\n',
        )
        self.assertEqual(
            new_monthly_note("<%tp.file.title%> / <%  tp.file.title   %>", "2027-12"),
            "2027-12 / 2027-12",
        )

    def test_rejects_other_tags_and_bad_months(self) -> None:
        with self.assertRaises(ValueError):
            new_monthly_note("<% tp.file.title %>\n<% tp.date.now() %>\n", "2027-01")
        for month in ("2027-13", "2027-1", "2027-00", "2027-01-01", ""):
            with self.subTest(month=month), self.assertRaises(ValueError):
                new_monthly_note("<% tp.file.title %>", month)


class PureModuleTest(unittest.TestCase):
    def test_no_network_or_files(self) -> None:
        path = Path(vault_ledger.__file__)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertLessEqual(imported, {"json", "re", "unicodedata", "datetime", "typing"})
        called = {
            node.func.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        self.assertTrue(called.isdisjoint({"open", "exec", "eval", "compile", "__import__"}))


if __name__ == "__main__":
    unittest.main()
