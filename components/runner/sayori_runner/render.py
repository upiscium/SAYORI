"""Building the digest body and the bodies of the single items (Markdown, no model).

Everything that came from outside (headline, title, summary, usage, note) is written as plain
text. The only links are to the original matter, and only when its URL is `https://`.
"""

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

from .collect import SOURCE_LABELS, SOURCES, Entry, Result

if TYPE_CHECKING:
    from .decisions import Block

KIND_MARKS = {
    "mail": "**[メール]**",
    "pr": "**[PR]**",
    "kagari": "**[KAGARI]**",
    "notification": "**[通知]**",
    "slack": "**[Slack]**",
    "muse": "**[澪]**",
}
# What a missing source's part is called in the line at the top.
MISSING_PARTS = {
    "gmail": "メール",
    "github": "GitHub ",
    "slack": "Slack ",
    "muse": "澪 からの知らせ",
}
# A source whose missing line is its own sentence.
MISSING_LINES = {
    "github-oracle": "> 自動の判断の記録を読めませんでした。その分は、次のまとめに入ります。"
}
ORACLE_HEADING = "### 自動で決めたこと"
NOTHING_NEW = "新しいものはありません。"
NOTHING_ELSE = "ほかに新しいものはありません。"

_SPECIAL = re.compile(r"([\\`*_\[\]<>#|!])")
_SPACES = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u0085  ]")
# Characters that would end the link's address or need quoting inside `(...)`.
_URL_REFUSED = re.compile(r"[\s\x00-\x1f\x7f<>\"'`\\\[\]{}|^]")


def one_line(text: str) -> str:
    """Line breaks and control characters become spaces."""
    return _SPACES.sub(" ", _CONTROL.sub(" ", text)).strip()


def plain(text: str) -> str:
    """`text` as Markdown that shows exactly these characters, on one line."""
    return _SPECIAL.sub(r"\\\1", one_line(text))


def safe_url(url: str) -> str | None:
    """The URL when it can be a link (`https://` only), else None."""
    if not url.startswith("https://") or _URL_REFUSED.search(url):
        return None
    return url.replace("(", "%28").replace(")", "%29")


def _link(url: str, label: str) -> str:
    safe = safe_url(url)
    return f"[{label}]({safe})" if safe else ""


def entry_title(entry: Entry) -> str:
    """The title of the single item (plain text, not Markdown)."""
    suffix = "（止まっています）" if entry.kind == "kagari" else ""
    return f"{one_line(entry.headline)}：{one_line(entry.title)}{suffix}"


def entry_line(entry: Entry) -> str:
    if entry.kind == "oracle":
        link = _link(entry.url, "開く")
        text = f"- {plain(entry.headline)}：{plain(entry.title)}"
        return f"{text} {link}" if link else text
    mark = KIND_MARKS.get(entry.kind, "**[ほか]**")
    text = f"- {mark} {plain(entry.headline)}：{plain(entry.title)}"
    if entry.kind == "kagari":
        text += "（止まっています）"
    if entry.summary and one_line(entry.summary):
        text += f" — {plain(entry.summary)}"
    link = _link(entry.url, "開く")
    return f"{text} {link}" if link else text


def item_body(entry: Entry) -> str:
    """The body of the single item: the summary, and the link to the original matter."""
    parts = []
    if entry.summary and one_line(entry.summary):
        parts.append(plain(entry.summary))
    if entry.caution and one_line(entry.caution):
        parts.append(f"**注意**：{plain(entry.caution)}")
    link = _link(entry.url, "元の用件を開く")
    parts.append(link or "（元の用件へのリンクはありません）")
    return "\n\n".join(parts)


def digest_body(results: Mapping[str, Result], decisions: "Block | None" = None) -> str:
    """The digest in the form of the design (section 8). `results` is keyed by source.

    `decisions` comes first, and what it covers is not listed again below."""
    order = [s for s in SOURCES if s in results] + [s for s in results if s not in SOURCES]
    blocks = [decisions.body] if decisions else []
    covered = decisions.covered if decisions else frozenset()
    missing = [
        MISSING_LINES[s]
        if s in MISSING_LINES
        else f"> {SOURCE_LABELS.get(s, plain(s))} を読めませんでした。"
        f"{MISSING_PARTS.get(s, plain(s))}の分は、次のまとめに入ります。"
        for s in order
        if not results[s].ok
    ]
    if missing:
        blocks.append("\n".join(missing))
    good = [results[s] for s in order if results[s].ok]

    def notes(wanted: str) -> list[str]:
        # A note goes after the section its source has lines in (要対応 first).
        found = []
        for result in good:
            if not result.note or not one_line(result.note):
                continue
            action = [e for e in result.action if e.dedupe_key not in covered]
            place = "action" if action else "info" if result.info else "none"
            if place == wanted:
                found.append(plain(result.note))
        return found

    for name, heading in (("action", "要対応"), ("info", "知っておくこと")):
        entries = [
            e for result in good for e in getattr(result, name) if e.dedupe_key not in covered
        ]
        lines = [entry_line(e) for e in entries if e.kind != "oracle"]
        decided = [entry_line(e) for e in entries if e.kind == "oracle"]
        if entries:
            block = f"## {heading}（{len(entries)} 件）"
            if lines:
                block += "\n\n" + "\n".join(lines)
            if decided:
                block += f"\n\n{ORACLE_HEADING}\n\n" + "\n".join(decided)
            for note in notes(name):
                block += f"\n\n{note}"
            blocks.append(block)
    left = [e for r in good for e in (*r.action, *r.info) if e.dedupe_key not in covered]
    if not left and not missing:
        blocks.append(NOTHING_ELSE if decisions else NOTHING_NEW)
    blocks.extend(notes("none"))
    usage = [plain(r.usage) for r in good if r.usage and one_line(r.usage)]
    if decisions and decisions.usage:
        usage.append(plain(decisions.usage))
    if usage:
        blocks.append("---\n利用量：" + "／".join(usage))
    return "\n\n".join(blocks) + "\n"
