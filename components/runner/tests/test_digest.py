"""What the digest collects, how it is put together, and what `digest` does with it."""

import io
import json
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from sayori_runner import github, render, state
from sayori_runner.cli import main
from sayori_runner.collect import Entry, Result, failed, gmail_placeholder

from .fakes import (
    FakeGh,
    FakeInbox,
    FakeNtfy,
    gh_comment,
    gh_issue,
    gh_notification,
    gh_oracle_issue,
    gh_pr,
)

INBOX_TOKEN = "inbox-token-SECRET-1"
NTFY_TOKEN = "ntfy-token-SECRET-2"
NOW = datetime(2026, 12, 14, 23, 30, tzinfo=UTC)  # 2026-12-15 08:30 in Japan
SINCE = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)
BEFORE = "2026-12-14T09:00:00Z"  # before SINCE
AFTER = "2026-12-14T10:00:00Z"  # after SINCE


class GhTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeGh()
        self.addCleanup(self.gh.close)

    def collect(self, since: datetime = SINCE) -> Result:
        self.gh.write()
        return github.collect("octo", since, self.gh.path)


class GitHubCollectTest(GhTestCase):
    def test_three_kinds_with_kind_key_and_url(self) -> None:
        self.gh.prs = [gh_pr("octo/app", 12, "PR の題")]
        self.gh.issues = [gh_issue("octo/tool", 34, "止まった Issue の題")]
        self.gh.notifications = [
            gh_notification("9001", "mention", AFTER, "other/lib", "Issue", 5, "通知の題"),
            gh_notification("9002", "assign", AFTER, "other/lib", "PullRequest", 6, "PR の通知"),
            gh_notification("9003", "review_requested", AFTER, "other/lib", "Release", None, "版"),
        ]
        result = self.collect()
        self.assertTrue(result.ok)
        self.assertEqual(result.info, ())
        self.assertIsNone(result.usage)
        self.assertIsNone(result.note)
        self.assertEqual(
            [(e.kind, e.headline, e.title, e.url, e.dedupe_key) for e in result.action],
            [
                (
                    "pr",
                    "octo/app #12",
                    "PR の題",
                    "https://github.com/octo/app/pull/12",
                    "github:pr:octo/app#12",
                ),
                (
                    "kagari",
                    "octo/tool #34",
                    "止まった Issue の題",
                    "https://github.com/octo/tool/issues/34",
                    "github:issue:octo/tool#34",
                ),
                (
                    "notification",
                    "other/lib #5",
                    "通知の題",
                    "https://github.com/other/lib/issues/5",
                    "github:notification:9001",
                ),
                (
                    "notification",
                    "other/lib #6",
                    "PR の通知",
                    "https://github.com/other/lib/pull/6",
                    "github:notification:9002",
                ),
                (
                    "notification",
                    "other/lib",
                    "版",
                    "https://github.com/other/lib",
                    "github:notification:9003",
                ),
            ],
        )

    def test_gh_is_asked_for_the_owner_open_non_draft_and_the_blocked_label(self) -> None:
        self.collect()
        prs, issues, notifications = self.gh.calls
        self.assertEqual(prs[:2], ["search", "prs"])
        for arg in ("--owner=octo", "--state=open", "--draft=false", "--limit=101"):
            self.assertIn(arg, prs)
        self.assertEqual(issues[:2], ["search", "issues"])
        for arg in ("--owner=octo", "--state=open", "--limit=101"):
            self.assertIn(arg, issues)
        self.assertEqual(issues[issues.index("--label") + 1], "kagari:blocked")
        self.assertEqual(
            notifications,
            ["api", "notifications?per_page=50&page=1&since=2026-12-14T09:30:00Z"],
        )

    def test_draft_pr_is_left_out(self) -> None:
        self.gh.prs = [gh_pr("octo/app", 1, isDraft=True), gh_pr("octo/app", 2)]
        self.assertEqual([e.dedupe_key for e in self.collect().action], ["github:pr:octo/app#2"])

    def test_prs_and_blocked_issues_do_not_depend_on_the_previous_time(self) -> None:
        self.gh.prs = [gh_pr("octo/app", 12)]
        self.gh.issues = [gh_issue("octo/app", 34)]
        for since in (NOW - timedelta(days=6), NOW):
            with self.subTest(since=since):
                self.assertEqual(len(self.collect(since).action), 2)

    def test_notifications_are_filtered_by_reason_and_previous_time(self) -> None:
        self.gh.notifications = [
            gh_notification("1", "review_requested", AFTER, number=1),
            gh_notification("2", "mention", AFTER, number=2),
            gh_notification("3", "assign", AFTER, number=3),
            gh_notification("4", "subscribed", AFTER, number=4),
            gh_notification("5", "author", AFTER, number=5),
            gh_notification("6", "ci_activity", AFTER, number=6),
            gh_notification("7", "mention", BEFORE, number=7),
            gh_notification("8", "mention", "2026-12-14T09:30:00Z", number=8),  # exactly SINCE
            gh_notification("9", "mention", "2026-12-14T18:30:01+09:00", number=9),  # 1 s after
        ]
        keys = [e.dedupe_key for e in self.collect().action]
        self.assertEqual(keys, [f"github:notification:{n}" for n in (1, 2, 3, 9)])
        # With an earlier previous time, the same output gives the older ones too.
        keys = [e.dedupe_key for e in self.collect(SINCE - timedelta(hours=1)).action]
        self.assertEqual(keys, [f"github:notification:{n}" for n in (1, 2, 3, 7, 8, 9)])

    def test_notification_about_a_waiting_pr_is_merged_into_the_pr(self) -> None:
        self.gh.prs = [gh_pr("octo/app", 12)]
        self.gh.issues = [gh_issue("octo/app", 34)]
        self.gh.notifications = [
            gh_notification("1", "review_requested", AFTER, "octo/app", "PullRequest", 12),
            gh_notification("2", "mention", AFTER, "octo/app", "Issue", 34),
            gh_notification("3", "mention", AFTER, "octo/app", "PullRequest", 13),
            gh_notification("4", "mention", AFTER, "octo/other", "PullRequest", 12),
        ]
        self.assertEqual(
            [e.dedupe_key for e in self.collect().action],
            [
                "github:pr:octo/app#12",
                "github:issue:octo/app#34",
                "github:notification:3",
                "github:notification:4",
            ],
        )

    def test_at_most_100_of_each_with_a_note(self) -> None:
        self.gh.prs = [gh_pr("octo/app", n) for n in range(1, 101)]
        self.gh.issues = [gh_issue("octo/app", n) for n in range(201, 301)]
        self.gh.notifications = [
            gh_notification(str(n), "mention", AFTER, "x/y", number=n) for n in range(1, 101)
        ]
        result = self.collect()
        self.assertEqual(len(result.action), 300)
        self.assertIsNone(result.note)

        self.gh.prs.append(gh_pr("octo/app", 101))
        result = self.collect()
        self.assertEqual(len([e for e in result.action if e.kind == "pr"]), 100)
        self.assertIn("判断待ちの PR", result.note)
        self.assertNotIn("通知", result.note)

        self.gh.issues.append(gh_issue("octo/app", 301))
        self.gh.notifications.append(gh_notification("101", "mention", AFTER, "x/y", number=101))
        result = self.collect()
        self.assertEqual(len(result.action), 300)
        for label in ("判断待ちの PR", "止まった Issue", "通知", "100 件"):
            self.assertIn(label, result.note)


KAGARI_LINE = (
    "kagari-mvi: merged by oracle — .kumiki/oracle/criteria.md#C1（oracle 1a2b3c4）。"
    "戻すには revert 5d6e7f8。"
)
DESIGN_LINE = (
    "設計セッション：merge した — .kumiki/oracle/criteria.md#C2（oracle 2cae4fe）。"
    "…戻すには revert 20fbffc6。"
)


class OracleCollectTest(GhTestCase):
    def collect_oracle(self, since: datetime = SINCE) -> Result:
        self.gh.write()
        return github.collect_oracle("octo", since, self.gh.path)

    def put(self, *comments: dict, number: int = 1) -> None:
        self.gh.oracle_issues = [gh_oracle_issue("octo/app", number)]
        self.gh.oracle_comments = {f"octo/app#{number}": list(comments)}

    def test_both_example_lines_are_collected_and_the_rest_is_not(self) -> None:
        self.put(
            gh_comment(1, KAGARI_LINE, AFTER),
            gh_comment(2, DESIGN_LINE, AFTER),
            gh_comment(3, "条項だけ .kumiki/oracle/criteria.md#C1", AFTER),
            gh_comment(4, "版だけ（oracle 2cae4fe）", AFTER),
            gh_comment(5, KAGARI_LINE, AFTER, login="someone"),
            gh_comment(6, KAGARI_LINE, BEFORE),
            gh_comment(7, KAGARI_LINE, "2026-12-14T09:30:00Z"),  # exactly SINCE
        )
        result = self.collect_oracle()
        self.assertTrue(result.ok)
        self.assertEqual(result.action, ())
        self.assertEqual(
            [(e.dedupe_key, e.headline, e.title, e.url) for e in result.info],
            [
                (
                    "github:oracle:1:1",
                    "octo/app #1",
                    KAGARI_LINE,
                    "https://github.com/octo/app/issues/1#issuecomment-1",
                ),
                (
                    "github:oracle:2:1",
                    "octo/app #1",
                    DESIGN_LINE,
                    "https://github.com/octo/app/issues/1#issuecomment-2",
                ),
            ],
        )
        self.assertIsNone(result.note)

    def test_the_search_asks_for_the_owner_the_marker_and_the_date(self) -> None:
        self.collect_oracle()
        self.assertEqual(len(self.gh.calls), 1)
        query = self.gh.calls[0][1]
        self.assertIn("user%3Aocto%20%22.kumiki%2Foracle%22%20in%3Acomments", query)
        self.assertIn("updated%3A%3E%3D2026-12-14", query)
        self.put(gh_comment(1, KAGARI_LINE, AFTER))
        self.collect_oracle()
        self.assertIn("since=2026-12-14T09:30:00Z", self.gh.calls[-1][1])

    def test_two_lines_in_one_comment_are_two_entries_with_different_keys(self) -> None:
        body = f"前置き\n{KAGARI_LINE}\n途中\n{DESIGN_LINE}"
        self.put(gh_comment(9, body, AFTER))
        keys = [e.dedupe_key for e in self.collect_oracle().info]
        self.assertEqual(keys, ["github:oracle:9:2", "github:oracle:9:4"])

    def test_a_long_line_is_cut_to_200_characters(self) -> None:
        line = KAGARI_LINE + "あ" * 300
        self.put(gh_comment(1, line, AFTER))
        title = self.collect_oracle().info[0].title
        self.assertEqual(len(title), 200)
        self.assertTrue(title.endswith("…"))

    def test_at_most_100_with_a_note(self) -> None:
        body = "\n".join(KAGARI_LINE for _ in range(100))
        self.put(gh_comment(1, body, AFTER))
        result = self.collect_oracle()
        self.assertEqual(len(result.info), 100)
        self.assertIsNone(result.note)
        self.put(gh_comment(1, body, AFTER), gh_comment(2, KAGARI_LINE, AFTER))
        result = self.collect_oracle()
        self.assertEqual(len(result.info), 100)
        self.assertIn("自動の判断の記録", result.note)
        self.assertIn("100 件", result.note)

    def test_failure_is_a_failed_result(self) -> None:
        self.put(gh_comment(1, KAGARI_LINE, AFTER))
        for what in ("oracle_search", "oracle_comments"):
            with self.subTest(what=what):
                self.gh.modes = {what: "exit"}
                self.assertEqual(self.collect_oracle(), failed("gh exited with 1"))
        self.gh.modes = {}
        self.assertTrue(self.collect_oracle().ok)

    def test_collect_of_the_rest_of_github_does_not_ask_for_the_records(self) -> None:
        self.put(gh_comment(1, KAGARI_LINE, AFTER))
        result = self.collect()
        self.assertEqual(result.info, ())
        self.assertFalse(any("search/issues" in c[1] for c in self.gh.calls if c[0] == "api"))


class GitHubFailureTest(GhTestCase):
    def test_non_zero_exit_timeout_and_non_json_each_fail(self) -> None:
        self.gh.prs = [gh_pr("octo/app", 12)]
        self.assertTrue(self.collect().ok)
        for what in ("prs", "issues", "notifications"):
            for mode, error in (
                ("exit", "gh exited with 1"),
                ("sleep", "gh timed out"),
                ("garbage", "gh output is not JSON"),
            ):
                with self.subTest(what=what, mode=mode):
                    self.gh.modes = {what: mode}
                    with mock.patch.object(github, "TIMEOUT_SECONDS", 0.5):
                        result = self.collect()
                    self.assertEqual(result, failed(error))
                    self.assertFalse(result.ok)
                    self.assertEqual(result.action, ())
        self.gh.modes = {}
        self.assertTrue(self.collect().ok)

    def test_timeout_is_sixty_seconds(self) -> None:
        self.assertEqual(github.TIMEOUT_SECONDS, 60)

    def test_missing_gh_fails(self) -> None:
        result = github.collect("octo", SINCE, str(self.gh.dir / "no-such-gh"))
        self.assertEqual(result, failed("gh not found"))

    def test_json_of_another_shape_fails(self) -> None:
        cases = {
            "prs": [{"message": "x"}, [{"number": 1}], [gh_pr("octo/app", 1, url=None)], ["x"]],
            "issues": [[gh_issue("octo/app", 1) | {"repository": {"nameWithOwner": "a/b/c"}}]],
            "notifications": [
                {"message": "Bad credentials"},
                [{"id": "1"}],
                [gh_notification("1", "mention", "yesterday")],
                [gh_notification("1", "mention", AFTER, repo="not a repo")],
            ],
        }
        for what, values in cases.items():
            for value in values:
                with self.subTest(what=what, value=value):
                    self.gh.prs, self.gh.issues, self.gh.notifications = [], [], []
                    setattr(self.gh, what, value)
                    self.assertEqual(self.collect(), failed("gh output has an unexpected shape"))


def entry(kind: str = "pr", n: int = 1, **fields: str) -> Entry:
    values = {
        "headline": f"octo/app #{n}",
        "title": f"題{n}",
        "url": f"https://github.com/octo/app/pull/{n}",
        "dedupe_key": f"test:{kind}:{n}",
    } | fields
    return Entry(kind=kind, **values)


class RenderTest(unittest.TestCase):
    def test_shape_of_the_digest(self) -> None:
        results = {
            "github": Result(
                ok=True,
                action=(entry("pr", 12), entry("kagari", 34), entry("notification", 5)),
                note="GitHub の注記",
            ),
            "gmail": Result(
                ok=True,
                action=(entry("mail", 1, headline="差出人", title="件名", summary="要点です"),),
                info=(entry("mail", 2, headline="別の人", title="共有", summary="資料"),),
                usage="Haiku 入力 182,000／出力 2,200 トークン",
                note="ほかに未読があります",
            ),
        }
        self.assertEqual(
            render.digest_body(results),
            "## 要対応（4 件）\n"
            "\n"
            "- **[メール]** 差出人：件名 — 要点です [開く](https://github.com/octo/app/pull/1)\n"
            "- **[PR]** octo/app \\#12：題12 [開く](https://github.com/octo/app/pull/12)\n"
            "- **[KAGARI]** octo/app \\#34：題34（止まっています）"
            " [開く](https://github.com/octo/app/pull/34)\n"
            "- **[通知]** octo/app \\#5：題5 [開く](https://github.com/octo/app/pull/5)\n"
            "\n"
            "ほかに未読があります\n"
            "\n"
            "GitHub の注記\n"
            "\n"
            "## 知っておくこと（1 件）\n"
            "\n"
            "- **[メール]** 別の人：共有 — 資料 [開く](https://github.com/octo/app/pull/2)\n"
            "\n"
            "---\n"
            "利用量：Haiku 入力 182,000／出力 2,200 トークン\n",
        )

    def test_sections_with_nothing_are_left_out(self) -> None:
        only_action = render.digest_body({"github": Result(ok=True, action=(entry(),))})
        self.assertIn("## 要対応（1 件）", only_action)
        self.assertNotIn("知っておくこと", only_action)
        self.assertNotIn("利用量", only_action)
        self.assertNotIn("---", only_action)
        self.assertNotIn(render.NOTHING_NEW, only_action)
        only_info = render.digest_body({"gmail": Result(ok=True, info=(entry("mail"),))})
        self.assertIn("## 知っておくこと（1 件）", only_info)
        self.assertNotIn("要対応", only_info)

    def test_note_follows_the_section_its_source_has_lines_in(self) -> None:
        body = render.digest_body(
            {
                "github": Result(ok=True, action=(entry(),)),
                "gmail": Result(ok=True, info=(entry("mail"),), note="ほかに未読があります"),
            }
        )
        self.assertLess(body.index("## 知っておくこと"), body.index("ほかに未読があります"))
        body = render.digest_body({"gmail": Result(ok=True, note="ほかに未読があります")})
        self.assertEqual(body, "新しいものはありません。\n\nほかに未読があります\n")

    def test_oracle_records_go_under_their_own_heading_in_info_only(self) -> None:
        records = tuple(
            Entry(
                "oracle",
                "octo/app #7",
                "記録 *1*",
                f"https://github.com/octo/app/issues/7#c{n}",
                f"github:oracle:{n}:1",
            )
            for n in (1, 2)
        )
        body = render.digest_body(
            {
                "github": Result(ok=True, action=(entry(),)),
                "github-oracle": Result(ok=True, info=records, note="GitHub：上限"),
                "gmail": Result(ok=True, info=(entry("mail", 2, headline="差出人"),)),
            }
        )
        action, info = body.split("## 知っておくこと")
        self.assertNotIn("記録", action)
        self.assertNotIn("自動で決めたこと", action)
        self.assertEqual(
            info,
            "（3 件）\n\n"
            "- **[メール]** 差出人：題2 [開く](https://github.com/octo/app/pull/2)\n\n"
            "### 自動で決めたこと\n\n"
            "- octo/app \\#7：記録 \\*1\\* [開く](https://github.com/octo/app/issues/7#c1)\n"
            "- octo/app \\#7：記録 \\*1\\* [開く](https://github.com/octo/app/issues/7#c2)\n\n"
            "GitHub：上限\n",
        )

    def test_oracle_failure_is_written_first_and_the_rest_of_github_stays(self) -> None:
        body = render.digest_body(
            {
                "github": Result(ok=True, action=(entry(),)),
                "github-oracle": failed("gh exited with 1"),
            }
        )
        self.assertTrue(body.startswith("> 自動の判断の記録を読めませんでした。"))
        self.assertIn("## 要対応（1 件）", body)
        self.assertNotIn("新しいものはありません", body)

    def test_no_records_leaves_the_digest_as_it_was(self) -> None:
        with_empty = render.digest_body(
            {"github": Result(ok=True, action=(entry(),)), "github-oracle": Result(ok=True)}
        )
        without = render.digest_body({"github": Result(ok=True, action=(entry(),))})
        self.assertEqual(with_empty, without)
        self.assertNotIn("自動で決めたこと", with_empty)
        nothing = render.digest_body({"github": Result(ok=True), "github-oracle": Result(ok=True)})
        self.assertEqual(nothing, render.NOTHING_NEW + "\n")

    def test_nothing_new(self) -> None:
        body = render.digest_body({"github": Result(ok=True), "gmail": Result(ok=True)})
        self.assertEqual(body, "新しいものはありません。\n")

    def test_missing_source_is_written_first_and_replaces_nothing_new(self) -> None:
        body = render.digest_body({"github": failed("x"), "gmail": Result(ok=True)})
        self.assertEqual(
            body, "> GitHub を読めませんでした。GitHub の分は、次のまとめに入ります。\n"
        )
        body = render.digest_body(
            {"github": Result(ok=True, action=(entry(),)), "gmail": failed("x")}
        )
        self.assertTrue(
            body.startswith(
                "> Gmail を読めませんでした。メールの分は、次のまとめに入ります。\n\n"
                "## 要対応（1 件）"
            )
        )

    def test_markdown_symbols_and_line_breaks_come_out_as_plain_text(self) -> None:
        symbols = "\\ ` * _ [ ] < > # | !"
        self.assertEqual(render.plain(symbols), r"\\ \` \* \_ \[ \] \< \> \# \| \!")
        self.assertEqual(render.plain("a\r\nb\n\n# c\td\x00e f"), r"a b \# c d e f")
        hostile = entry(
            "mail",
            headline="**悪い人** <img src=x>",
            title="[押す](javascript:alert(1))\n# 見出し",
            summary="![絵](https://evil.example/x.png)\n\n- 項目 | `code` _強調_\n> 引用",
            url="javascript:alert(1)",
        )
        line = render.entry_line(hostile)
        self.assertEqual(
            line,
            "- **[メール]** \\*\\*悪い人\\*\\* \\<img src=x\\>："
            "\\[押す\\](javascript:alert(1)) \\# 見出し — "
            "\\!\\[絵\\](https://evil.example/x.png) - 項目 \\| \\`code\\` \\_強調\\_ \\> 引用",
        )
        self.assertNotIn("\n", line)
        # Every symbol that could start markup is escaped: no link, image, tag or emphasis.
        self.assertIsNone(_unescaped(line.removeprefix("- **[メール]** ")))
        body = render.digest_body({"gmail": Result(ok=True, action=(hostile,), note="[a](b)\n# c")})
        self.assertEqual(body.count("\n## "), 0)
        self.assertEqual(len(body.splitlines()), 5)
        self.assertIn("\\[a\\](b) \\# c", body)
        item = render.item_body(hostile)
        self.assertNotIn("](", item.replace("\\](", ""))
        self.assertIn("リンクはありません", item)

    def test_only_https_urls_become_links(self) -> None:
        for url in (
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "http://github.com/octo/app/pull/1",
            "data:text/html,x",
            " https://github.com/x",
            "https://github.com/x y",
            "https://github.com/x\n\n# 見出し",
            "https://github.com/x> <script>",
            'https://github.com/x "title"',
            "//github.com/x",
            "",
        ):
            with self.subTest(url=url):
                self.assertIsNone(render.safe_url(url))
                line = render.entry_line(entry(url=url))
                self.assertEqual(line, "- **[PR]** octo/app \\#1：題1")
                self.assertNotIn("](", render.item_body(entry(url=url)))
        self.assertEqual(
            render.entry_line(entry(url="https://github.com/a/b/pull/1?x=(y)")),
            "- **[PR]** octo/app \\#1：題1 [開く](https://github.com/a/b/pull/1?x=%28y%29)",
        )

    def test_item_body_is_the_summary_and_the_link(self) -> None:
        self.assertEqual(
            render.item_body(entry("mail", summary="要点 *1*\n続き")),
            "要点 \\*1\\* 続き\n\n[元の用件を開く](https://github.com/octo/app/pull/1)",
        )
        self.assertEqual(
            render.item_body(entry()), "[元の用件を開く](https://github.com/octo/app/pull/1)"
        )
        self.assertEqual(
            render.entry_title(entry("kagari", title="a\nb")), "octo/app #1：a b（止まっています）"
        )


def _unescaped(text: str) -> str | None:
    """The first Markdown symbol in `text` that has no backslash before it (None: none)."""
    position = 0
    while position < len(text):
        if text[position] == "\\":
            position += 2
            continue
        if text[position] in "\\`*_[]<>#|!":
            return text[position]
        position += 1
    return None


class StateTest(unittest.TestCase):
    DEFAULT = NOW - timedelta(hours=24)

    def item(self, *comments: str) -> dict:
        events = [{"type": "created", "actor": "sayori", "body": None}]
        events += [{"type": "comment", "actor": "sayori", "body": c} for c in comments]
        return {"id": 12, "events": events}

    def line(self, github_time: object, gmail_time: object) -> str:
        return "sayori-digest-state: " + json.dumps(
            {"cursors": {"github": github_time, "gmail": gmail_time}}
        )

    def test_each_source_has_its_own_time(self) -> None:
        item = self.item(self.line("2026-12-14T09:30:00Z", "2026-12-13T23:30:00+00:00"))
        self.assertEqual(
            state.cursors(item, NOW, ("github", "gmail")),
            {
                "github": datetime(2026, 12, 14, 9, 30, tzinfo=UTC),
                "gmail": datetime(2026, 12, 13, 23, 30, tzinfo=UTC),
            },
        )

    def test_the_last_state_line_counts(self) -> None:
        item = self.item(
            self.line("2026-12-12T00:00:00Z", "2026-12-12T00:00:00Z"),
            "ただの記録",
            self.line("2026-12-14T09:30:00Z", "2026-12-14T09:30:00Z"),
            "sayori-digest-state:{}",  # no space after the colon: not a state line
        )
        item["events"].append(
            {"type": "read", "actor": "human", "body": self.line("2026-12-13T00:00:00Z", None)}
        )
        self.assertEqual(
            state.cursors(item, NOW, ("github", "gmail"))["github"],
            datetime(2026, 12, 14, 9, 30, tzinfo=UTC),
        )

    def test_missing_unreadable_or_old_gives_24_hours_before(self) -> None:
        default = {"github": self.DEFAULT, "gmail": self.DEFAULT}
        cases = {
            "no item": None,
            "no events": {"id": 12},
            "no state line": self.item("ただの記録"),
            "not JSON": self.item("sayori-digest-state: {oops"),
            "not an object": self.item("sayori-digest-state: [1]"),
            "no cursors": self.item('sayori-digest-state: {"usage": null}'),
            "values of another type": self.item(self.line(5, None)),
            "values that are not times": self.item(self.line("yesterday", "")),
            "older than 7 days": self.item(
                self.line("2026-12-07T23:29:59Z", "2020-01-01T00:00:00Z")
            ),
            "later than now": self.item(self.line("2026-12-14T23:30:01Z", "2027-01-01T00:00:00Z")),
        }
        for name, item in cases.items():
            with self.subTest(name):
                self.assertEqual(state.cursors(item, NOW, ("github", "gmail")), default)

    def test_exactly_7_days_is_kept_and_sources_fall_back_separately(self) -> None:
        item = self.item(self.line("2026-12-07T23:30:00Z", "2026-12-01T00:00:00Z"))
        self.assertEqual(
            state.cursors(item, NOW, ("github", "gmail")),
            {"github": NOW - timedelta(days=7), "gmail": self.DEFAULT},
        )
        # The same record read at another time: what was fresh becomes too old.
        later = NOW + timedelta(seconds=1)
        self.assertEqual(
            state.cursors(item, later, ("github", "gmail"))["github"], later - timedelta(hours=24)
        )

    def test_line_round_trips(self) -> None:
        times = {"github": NOW, "gmail": SINCE}
        text = state.line(times, {})
        self.assertEqual(
            text,
            'sayori-digest-state: {"cursors": {"github": "2026-12-14T23:30:00Z",'
            ' "gmail": "2026-12-14T09:30:00Z"}}',
        )
        self.assertEqual(state.cursors(self.item(text), NOW, ("github", "gmail")), times)
        with_usage = state.line(times, {"gmail": "Haiku 入力 10"})
        self.assertEqual(
            json.loads(with_usage.removeprefix(state.PREFIX))["usage"], {"gmail": "Haiku 入力 10"}
        )


TITLE = "TITLE-SECRET 判断してほしい PR"
SUMMARY = "SUMMARY-SECRET 要点"
PR = Entry(
    "pr", "octo/app #12", TITLE, "https://github.com/octo/app/pull/12", "github:pr:octo/app#12"
)
BLOCKED = Entry(
    "kagari",
    "octo/app #34",
    "止まった",
    "https://github.com/octo/app/issues/34",
    "github:issue:octo/app#34",
)
MAIL = Entry("mail", "差出人", "件名", "https://mail.example.test/t/1", "gmail:t1", SUMMARY)
MAIL_INFO = Entry("mail", "別の人", "共有", "https://mail.example.test/t/2", "gmail:t2", "資料")


class DigestCommandTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.inbox = FakeInbox(INBOX_TOKEN)
        self.addCleanup(self.inbox.close)
        self.ntfy = FakeNtfy(NTFY_TOKEN)
        self.addCleanup(self.ntfy.close)
        self.env = {
            "SAYORI_INBOX_URL": self.inbox.url,
            "SAYORI_INBOX_INTERNAL_TOKEN": INBOX_TOKEN,
            "SAYORI_PUBLIC_URL": "https://sayori.example.test",
            "SAYORI_NTFY_URL": self.ntfy.url,
            "SAYORI_NTFY_TOPIC": "sayori-test",
            "SAYORI_NTFY_TOKEN": NTFY_TOKEN,
            "SAYORI_GITHUB_OWNER": "octo",
        }
        self.results = {
            "github": Result(ok=True, action=(PR, BLOCKED)),
            "gmail": Result(ok=True, action=(MAIL,), info=(MAIL_INFO,)),
        }
        self.since: list[tuple[str, datetime]] = []  # what each collector was called with
        self.printed = ""

    def collectors(self) -> dict:
        def make(source: str):
            def collect(since: datetime) -> Result:
                self.since.append((source, since))
                return self.results[source]

            return collect

        return {source: make(source) for source in self.results}

    def digest(self, slot: str = "morning", now: datetime = NOW) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = main(
            ["digest", "--slot", slot],
            env=self.env,
            now=lambda: now,
            collectors=self.collectors(),
            stdout=out,
            stderr=err,
        )
        self.printed += out.getvalue() + err.getvalue()
        return code, out.getvalue(), err.getvalue()

    def digests(self) -> list[dict]:
        return [i for i in self.inbox.items if i["dedupe_key"].startswith("digest:")]

    def singles(self) -> list[dict]:
        return [i for i in self.inbox.items if not i["dedupe_key"].startswith("digest:")]

    def recorded(self, item: dict) -> dict:
        (comment,) = self.inbox.comments(item)
        self.assertTrue(comment.startswith("sayori-digest-state: "))
        return json.loads(comment.removeprefix("sayori-digest-state: "))

    def paths(self, suffix: str) -> list[str]:
        return [r["path"] for r in self.inbox.requests if r["path"].endswith(suffix)]


class DigestCommandTest(DigestCommandTestCase):
    def test_single_items_then_the_digest_and_one_notification(self) -> None:
        code, out, err = self.digest()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out.splitlines(),
            [
                "digest: github ok (2 action, 0 info)",
                "digest: gmail ok (1 action, 1 info)",
                "digest: created 3 items",
                "digest: created item 15",
                "digest: recorded state on item 15",
                "notify: sent item 15",
            ],
        )
        # The single items come first: one per thing to act on, none for the info line.
        self.assertEqual(
            [
                (i["id"], i["kind"], i["source"], i["source_ref"], i["dedupe_key"], i["title"])
                for i in self.inbox.items[:3]
            ],
            [
                (12, "notice", "github", PR.url, PR.dedupe_key, f"octo/app #12：{TITLE}"),
                (
                    13,
                    "notice",
                    "github",
                    BLOCKED.url,
                    BLOCKED.dedupe_key,
                    "octo/app #34：止まった（止まっています）",
                ),
                (14, "notice", "gmail", MAIL.url, MAIL.dedupe_key, "差出人：件名"),
            ],
        )
        self.assertEqual(self.inbox.items[2]["body"], f"{SUMMARY}\n\n[元の用件を開く]({MAIL.url})")
        digest = self.inbox.items[3]
        self.assertEqual(len(self.inbox.items), 4)
        self.assertEqual(
            (digest["id"], digest["source"], digest["source_ref"], digest["dedupe_key"]),
            (15, "sayori", None, "digest:2026-12-15:morning"),
        )
        self.assertEqual(digest["body"], render.digest_body(self.results))
        self.assertIn("## 要対応（3 件）", digest["body"])
        self.assertIn("## 知っておくこと（1 件）", digest["body"])

        # Only the digest is notified, once.
        self.assertEqual(self.paths("/notified"), ["/internal/items/15/notified"])
        self.assertEqual([m["title"] for m in self.ntfy.messages], ["12/15 朝のまとめ"])
        self.assertEqual(len(self.ntfy.requests), 1)
        for item in self.singles():
            self.assertFalse(self.inbox.notified(item))
        self.assertTrue(self.inbox.notified(digest))

        # The record: both sources were collected up to the start of this run.
        self.assertEqual(self.paths("/comments"), ["/internal/items/15/comments"])
        self.assertEqual(
            self.recorded(digest),
            {"cursors": {"github": "2026-12-14T23:30:00Z", "gmail": "2026-12-14T23:30:00Z"}},
        )
        posts = [r["path"] for r in self.inbox.requests if r["method"] == "POST"]
        self.assertEqual(posts[:4], ["/internal/items"] * 4)

    def test_second_start_of_the_same_run_adds_and_changes_nothing(self) -> None:
        self.assertEqual(self.digest()[0], 0)
        before = json.dumps(self.inbox.items, sort_keys=True)
        body = self.digests()[0]["body"]
        # Even if what is collected has changed, the digest of this run stays as it is.
        self.results["github"] = Result(ok=True, action=(BLOCKED,))
        self.results["gmail"] = Result(ok=True, action=(MAIL,), usage="Haiku 入力 10")
        code, out, _ = self.digest()
        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines(),
            [
                "digest: github ok (1 action, 0 info)",
                "digest: gmail ok (1 action, 0 info)",
                "digest: created 0 items",
                "digest: item 15 already exists",
                "notify: already sent item 15",
            ],
        )
        self.assertEqual(json.dumps(self.inbox.items, sort_keys=True), before)
        self.assertEqual(len(self.singles()), 3)
        self.assertEqual(len(self.digests()), 1)
        self.assertEqual(self.digests()[0]["body"], body)
        self.assertEqual(len(self.paths("/comments")), 1)
        self.assertEqual(len(self.ntfy.requests), 1)

    def test_the_same_matter_in_the_next_run_makes_no_second_item(self) -> None:
        self.digest("morning")
        self.digest("evening")
        self.assertEqual(len(self.singles()), 3)
        self.assertEqual(len(self.digests()), 2)
        self.assertIn(TITLE, self.digests()[1]["body"])  # still listed
        self.assertEqual(len(self.ntfy.messages), 2)

    def test_nothing_new(self) -> None:
        self.results = {"github": Result(ok=True), "gmail": gmail_placeholder(NOW)}
        code, out, _ = self.digest()
        self.assertEqual(code, 0)
        self.assertIn("digest: created 0 items", out)
        (item,) = self.inbox.items
        self.assertEqual(item["body"], "新しいものはありません。\n")
        self.assertEqual(len(self.ntfy.messages), 1)

    def test_mail_with_a_draft_becomes_an_item_that_waits_for_go(self) -> None:
        with_draft = Entry(
            kind="mail",
            headline="田中",
            title="日程の確認",
            url="https://mail.google.com/mail/u/0/#all/1a27996ee215f0ec",
            dedupe_key="gmail:1a27996ee215f0ec",
            summary="候補日の返事が要る。",
            draft="火曜の午後で参加できます。",
            caution="日程は本人が確かめる。",
        )
        without = Entry(
            kind="mail",
            headline="佐藤",
            title="資料の共有",
            url="https://mail.google.com/mail/u/0/#all/2b00000000000002",
            dedupe_key="gmail:2b00000000000002",
        )
        self.results = {
            "github": Result(ok=True),
            "gmail": Result(ok=True, action=(with_draft, without)),
        }
        code, _, _ = self.digest()
        self.assertEqual(code, 0)
        made = {
            r["json"]["dedupe_key"]: r["json"]
            for r in self.inbox.requests
            if r["method"] == "POST" and r["path"] == "/internal/items"
        }
        approval = made["gmail:1a27996ee215f0ec"]
        self.assertEqual(approval["kind"], "approval")
        self.assertEqual(approval["draft"], "火曜の午後で参加できます。")
        self.assertEqual(approval["source"], "gmail")
        self.assertIn("**注意**：日程は本人が確かめる。", approval["body"])
        notice = made["gmail:2b00000000000002"]
        self.assertEqual(notice["kind"], "notice")
        self.assertNotIn("draft", notice)
        self.assertEqual(len(self.ntfy.messages), 1)  # only the digest is notified

    def test_usage_goes_to_the_end_of_the_body_and_into_the_record(self) -> None:
        self.results["gmail"] = Result(ok=True, usage="Haiku 入力 182,000／出力 2,200 トークン")
        self.digest()
        (digest,) = self.digests()
        self.assertTrue(
            digest["body"].endswith("\n\n---\n利用量：Haiku 入力 182,000／出力 2,200 トークン\n")
        )
        self.assertEqual(
            self.recorded(digest)["usage"], {"gmail": "Haiku 入力 182,000／出力 2,200 トークン"}
        )

    def test_stdout_and_stderr_have_no_title_summary_or_url(self) -> None:
        self.digest()
        self.digest()
        self.results["github"] = failed("gh exited with 1")
        self.digest("evening")
        self.inbox.fail_comments = 500
        self.digest("morning", NOW + timedelta(days=1))
        self.inbox.fail_status = 500
        self.digest("evening", NOW + timedelta(days=1))
        self.assertIn("digest: created 3 items", self.printed)
        self.assertIn("digest: github failed (gh exited with 1)", self.printed)
        self.assertIn("could not record state", self.printed)
        for hidden in (
            "TITLE-SECRET",
            "SUMMARY-SECRET",
            "止まった",
            "件名",
            "差出人",
            "octo/app",
            "github.com",
            "mail.example.test",
            "https://",
            "github:pr",
            "gmail:t1",
            INBOX_TOKEN,
            NTFY_TOKEN,
            "LEAK-IN-ERROR-BODY",
        ):
            self.assertNotIn(hidden, self.printed)


class DigestFailureTest(DigestCommandTestCase):
    def test_one_source_failing_gives_a_digest_of_the_rest(self) -> None:
        self.assertEqual(self.digest("morning")[0], 0)
        first = self.recorded(self.digests()[0])["cursors"]
        self.assertEqual(first["github"], "2026-12-14T23:30:00Z")

        evening = NOW + timedelta(hours=10)
        self.results["github"] = failed("gh timed out")
        code, out, err = self.digest("evening", evening)
        self.assertEqual(code, 0)
        self.assertEqual(err, "digest: github failed (gh timed out)\n")
        self.assertIn("digest: gmail ok (1 action, 1 info)", out)
        digest = self.digests()[1]
        self.assertTrue(
            digest["body"].startswith(
                "> GitHub を読めませんでした。GitHub の分は、次のまとめに入ります。\n\n"
                "## 要対応（1 件）\n\n- **[メール]** 差出人：件名"
            )
        )
        self.assertNotIn("[PR]", digest["body"])
        self.assertTrue(self.inbox.notified(digest))
        # GitHub stays at the morning's time; Gmail moves to this run's start.
        self.assertEqual(
            self.recorded(digest)["cursors"],
            {"github": "2026-12-14T23:30:00Z", "gmail": "2026-12-15T09:30:00Z"},
        )

        # The next run collects GitHub from the morning, Gmail from the evening.
        self.results["github"] = Result(ok=True, action=(PR,))
        self.since.clear()
        self.assertEqual(self.digest("morning", NOW + timedelta(days=1))[0], 0)
        self.assertEqual(dict(self.since), {"github": NOW, "gmail": evening})
        self.assertNotIn("読めませんでした", self.digests()[2]["body"])

    def test_gmail_failing_is_written_too(self) -> None:
        self.results["gmail"] = failed("claude failed")
        self.assertEqual(self.digest()[0], 0)
        (digest,) = self.digests()
        self.assertTrue(
            digest["body"].startswith(
                "> Gmail を読めませんでした。メールの分は、次のまとめに入ります。\n\n"
                "## 要対応（2 件）"
            )
        )
        cursors = self.recorded(digest)["cursors"]
        self.assertEqual(cursors["github"], "2026-12-14T23:30:00Z")
        self.assertEqual(cursors["gmail"], "2026-12-13T23:30:00Z")  # the 24 hours it started from

    def test_both_sources_failing_makes_nothing_and_exits_1(self) -> None:
        self.results = {"github": failed("gh not found"), "gmail": failed("claude failed")}
        code, out, err = self.digest()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("digest: github failed (gh not found)", err)
        self.assertIn("digest: gmail failed (claude failed)", err)
        self.assertEqual(self.inbox.items, [])
        self.assertEqual([r["method"] for r in self.inbox.requests], ["GET"])
        self.assertEqual(self.ntfy.requests, [])

        # With one of them back, the same start does make the items.
        self.results["github"] = Result(ok=True, action=(PR,))
        self.assertEqual(self.digest()[0], 0)
        self.assertEqual(len(self.inbox.items), 2)

    def test_record_failure_exits_1_and_the_next_run_collects_again(self) -> None:
        self.assertEqual(self.digest("morning")[0], 0)
        for status in (500, 422, 404):
            with self.subTest(status=status):
                del self.inbox.items[4:]
                self.ntfy.messages.clear()
                self.inbox.fail_comments = status
                code, out, err = self.digest("evening", NOW + timedelta(hours=10))
                self.assertEqual(code, 1)
                self.assertIn(f"digest: could not record state (status {status})", err)
                evening = self.digests()[1]  # the item stays, and is notified
                self.assertEqual(self.inbox.comments(evening), [])
                self.assertTrue(self.inbox.notified(evening))
                self.assertEqual(len(self.ntfy.messages), 1)

                # A second start of that run does not add the record afterwards.
                self.inbox.fail_comments = None
                self.assertEqual(self.digest("evening", NOW + timedelta(hours=10))[0], 0)
                self.assertEqual(self.inbox.comments(evening), [])
        # The newest digest has no record, so the next run goes back 24 hours.
        self.since.clear()
        next_run = NOW + timedelta(days=1)
        self.assertEqual(self.digest("morning", next_run)[0], 0)
        self.assertEqual(
            dict(self.since),
            {"github": next_run - timedelta(hours=24), "gmail": next_run - timedelta(hours=24)},
        )

    def test_single_item_failure_makes_no_digest(self) -> None:
        self.inbox.fail_status = None
        original = self.inbox.respond
        seen = {"posts": 0}

        def respond(record: dict) -> tuple:
            if record["method"] == "POST" and record["path"] == "/internal/items":
                seen["posts"] += 1
                if seen["posts"] == 2:
                    return 500, {"detail": "LEAK-IN-ERROR-BODY"}, {}
            return original(record)

        self.inbox.respond = respond
        code, _, err = self.digest()
        self.assertEqual(code, 1)
        self.assertIn("digest: inbox failed (status 500)", err)
        self.assertEqual(len(self.singles()), 1)
        self.assertEqual(self.digests(), [])
        self.assertEqual(self.ntfy.requests, [])
        # The next start of the same run continues without doubling.
        self.assertEqual(self.digest()[0], 0)
        self.assertEqual(len(self.singles()), 3)
        self.assertEqual(len(self.digests()), 1)


class PreviousTimeTest(DigestCommandTestCase):
    """The time each collector is given, with the clock and the inbox's records replaced."""

    def since_for(self, now: datetime = NOW) -> dict[str, datetime]:
        self.since.clear()
        self.assertEqual(self.digest("evening", now)[0], 0)
        del self.inbox.items[-1]  # so the next call in a test sees the same newest digest
        return dict(self.since)

    def add_digest(self, key: str, *comments: str) -> None:
        item = self.inbox.add_item(dedupe_key=key)
        item["events"] += [{"type": "comment", "actor": "sayori", "body": c} for c in comments]

    def test_no_digest_yet_means_24_hours_before(self) -> None:
        day = timedelta(hours=24)
        self.assertEqual(self.since_for(), {"github": NOW - day, "gmail": NOW - day})
        self.assertEqual(
            self.inbox.requests[0]["path"], "/internal/items/latest?key_prefix=digest%3A"
        )
        other = datetime(2027, 3, 1, 9, 30, tzinfo=UTC)
        self.assertEqual(self.since_for(other), {"github": other - day, "gmail": other - day})

    def test_times_come_from_the_newest_digest_per_source(self) -> None:
        self.add_digest(
            "digest:2026-12-14:morning",
            'sayori-digest-state: {"cursors": {"github": "2026-12-10T00:00:00Z",'
            ' "gmail": "2026-12-10T00:00:00Z"}}',
        )
        self.add_digest(
            "digest:2026-12-14:evening",
            'sayori-digest-state: {"cursors": {"github": "2026-12-12T01:02:03Z",'
            ' "gmail": "2026-12-14T09:30:00Z"}, "usage": null}',
        )
        self.add_digest("digest-missed:2026-12-15:morning", "sayori-digest-state: {}")
        self.assertEqual(
            self.since_for(),
            {
                "github": datetime(2026, 12, 12, 1, 2, 3, tzinfo=UTC),
                "gmail": datetime(2026, 12, 14, 9, 30, tzinfo=UTC),
            },
        )

    def test_unreadable_record_or_older_than_7_days_means_24_hours_before(self) -> None:
        day = timedelta(hours=24)
        good = "2026-12-14T09:30:00Z"
        cases = {
            "no record": [],
            "not JSON": ["sayori-digest-state: not json"],
            "another comment": ["人が書いた記録"],
        }
        for name, comments in cases.items():
            with self.subTest(name):
                self.inbox.items.clear()
                self.add_digest("digest:2026-12-14:evening", *comments)
                self.assertEqual(self.since_for(), {"github": NOW - day, "gmail": NOW - day})
        self.inbox.items.clear()
        self.add_digest(
            "digest:2026-12-14:evening",
            'sayori-digest-state: {"cursors": {"github": "2026-12-07T23:30:00Z",'
            f' "gmail": "{good}"}}}}',
        )
        gmail = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)
        # Exactly 7 days old at NOW: kept. One second later it is too old.
        self.assertEqual(self.since_for(NOW), {"github": NOW - timedelta(days=7), "gmail": gmail})
        later = NOW + timedelta(seconds=1)
        self.assertEqual(self.since_for(later), {"github": later - day, "gmail": gmail})

    def test_inbox_failure_while_reading_the_previous_time_exits_1(self) -> None:
        self.inbox.fail_status = 503
        code, out, err = self.digest()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("digest: inbox failed (status 503)", err)
        self.assertEqual(self.since, [])


class DigestWithGhTest(DigestCommandTestCase):
    """`digest` with the real GitHub collector over the fake `gh`."""

    def setUp(self) -> None:
        super().setUp()
        self.gh = FakeGh()
        self.addCleanup(self.gh.close)

    def collectors(self) -> dict:
        self.gh.write()
        return {"github": github.collector("octo", self.gh.path), "gmail": gmail_placeholder}

    def test_github_items_and_the_time_filter_across_runs(self) -> None:
        self.gh.prs = [gh_pr("octo/app", 12, "[x](javascript:alert(1))\n# 大きい字")]
        self.gh.issues = [gh_issue("octo/app", 34, "止まった")]
        self.gh.notifications = [
            gh_notification("77", "mention", "2026-12-14T20:00:00Z", "x/y", "Issue", 5, "呼ばれた")
        ]
        code, out, _ = self.digest("morning")
        self.assertEqual(code, 0)
        self.assertIn("digest: github ok (3 action, 0 info)", out)
        self.assertIn("digest: gmail ok (0 action, 0 info)", out)
        self.assertEqual(
            [(i["dedupe_key"], i["source"], i["source_ref"]) for i in self.singles()],
            [
                ("github:pr:octo/app#12", "github", "https://github.com/octo/app/pull/12"),
                ("github:issue:octo/app#34", "github", "https://github.com/octo/app/issues/34"),
                ("github:notification:77", "github", "https://github.com/x/y/issues/5"),
            ],
        )
        body = self.digests()[0]["body"]
        self.assertIn(
            "- **[PR]** octo/app \\#12：\\[x\\](javascript:alert(1)) \\# 大きい字"
            " [開く](https://github.com/octo/app/pull/12)\n",
            body,
        )
        self.assertIn(
            "- **[通知]** x/y \\#5：呼ばれた [開く](https://github.com/x/y/issues/5)", body
        )

        # Evening: the PR and the Issue are listed again; the old notification is not.
        code, out, _ = self.digest("evening", NOW + timedelta(hours=10))
        self.assertEqual(code, 0)
        self.assertIn("digest: github ok (2 action, 0 info)", out)
        self.assertIn("digest: created 0 items", out)
        self.assertEqual(len(self.singles()), 3)
        evening = self.digests()[1]["body"]
        self.assertIn("## 要対応（2 件）", evening)
        self.assertNotIn("[通知]", evening)
        self.assertIn("since=2026-12-14T23:30:00Z", self.gh.calls[-1][1])

    def test_gh_failing_is_written_at_the_top(self) -> None:
        self.gh.modes = {"issues": "exit"}
        code, _, err = self.digest()
        self.assertEqual(code, 0)
        self.assertEqual(err, "digest: github failed (gh exited with 1)\n")
        (digest,) = self.inbox.items
        self.assertEqual(
            digest["body"], "> GitHub を読めませんでした。GitHub の分は、次のまとめに入ります。\n"
        )
        self.assertNotIn("LEAK-IN-GH", self.printed + digest["body"])


if __name__ == "__main__":
    unittest.main()
