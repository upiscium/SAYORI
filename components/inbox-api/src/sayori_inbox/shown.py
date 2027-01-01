"""An operation as the owner sees it before allowing it: all of it, and nothing in disguise.

Worded here once, for the inbox screen and for the main session. A browser would also round the
large numbers in the raw input.
"""

import json
import unicodedata
from typing import Any

# Format, control, unassigned, private and separator characters show as nothing or as a space.
_CATEGORIES = {"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp", "Zs"}
# The same for these, which have the category of a letter, a mark or a symbol. U+27E6 opens our
# own notation, so it is written as a number too.
_OTHERS = (
    {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0, 0x27E6}
    | set(range(0x180B, 0x1810))
    | set(range(0xFE00, 0xFE10))
    | set(range(0xE0100, 0xE01F0))
)


COMMAND_FOLLOWS = "実行するコマンド（ここから最後まで全部）："
CHECK_TOOL = "check_later"
CHECK_REPEATS = (
    "後で確かめるためのコマンド。許可すると、この作業の間は、確認の時刻のたびに、"
    "同じコマンドがサンドボックスの外で動く（通信もできる）。読むだけのものかを見てください。"
    "作業の確認が上限の回数を超えたら、予約のたびに、もう一度聞きます。"
)

CHECK_MORE = "この作業の確認が上限の回数に達しました。あと 1 回、次の予約を許しますか。"


def is_check(tool: str) -> bool:
    """`check_later`, whatever server the worker has it from."""
    return tool.rpartition("__")[2] == CHECK_TOOL


PUBLISH_TOOL = "publish"
PUBLISH = (
    "作業役の変更を GitHub に出す（ブランチの push と Draft PR の作成）。"
    "公開のリポジトリなら、誰でも読めるようになる。出すと、変えたコードが CI で動くことがある。"
    "変更の中身（差分）は、ここには出ていない。"
)
PUBLISH_WORKFLOWS = (
    "注意：.github/ の中を変えています。GitHub Actions の設定なら、出した時点で動くことがあります。"
)
# What the worker did without a question, and what it left. First: the owner looks here for what
# nobody asked for. None of it goes out.
PUBLISH_OWN = ("聞かずに続けたこと", "残り")
PUBLISH_BODY = "Draft PR の本文（ここから最後まで全部）："


def visible(text: str, keep: str = "") -> str:
    """Write what nobody sees, and what turns the text around, as `⟦U+202E⟧`."""

    def one(char: str) -> str:
        if char in " \n\t" or char in keep:
            return char
        hidden = unicodedata.category(char) in _CATEGORIES or ord(char) in _OTHERS
        return f"⟦U+{ord(char):04X}⟧" if hidden else char

    return "".join(map(one, text))


def operation(tool: str, tool_input: dict[str, Any]) -> str:
    """Bash reads as a command; every other tool as the values it is called with.

    The command comes last, under a line that says so: whatever it holds, it cannot pass for a
    note of ours that follows it. The note goes on one line, in quotes.
    """
    if tool == PUBLISH_TOOL:
        return _publish(tool_input)
    if not (tool == "Bash" or is_check(tool)) or not isinstance(tool_input.get("command"), str):
        note = f"{CHECK_MORE}\n" if is_check(tool) else ""
        return note + visible(json.dumps(tool_input, ensure_ascii=False, indent=2))
    rest = dict(tool_input)
    command = rest.pop("command")
    parts = [CHECK_REPEATS] if is_check(tool) else []
    if tool == "Bash" and "description" in rest:
        note = json.dumps(rest.pop("description"), ensure_ascii=False)
        parts.append(f"作業役の説明（正しいとは限りません）：{note}")
    if rest:
        parts.append(f"ほかの値：{json.dumps(rest, ensure_ascii=False)}")
    parts.append(f"{COMMAND_FOLLOWS}\n{command}")
    return visible("\n".join(parts))


def _publish(given: dict[str, Any]) -> str:
    """The text of the pull request comes last, so it cannot pass for a note of ours."""
    if any(not isinstance(given.get(k), str) for k in ("body", "title", "files")):
        return visible(json.dumps(given, ensure_ascii=False, indent=2))
    rest = {k: v for k, v in given.items() if k not in ("body", "title", "files", "workflows")}
    own = [k for k in PUBLISH_OWN if isinstance(rest.get(k), list) and rest[k]]
    parts = [_bullets(k, rest.pop(k)) for k in own] + [PUBLISH]
    if given.get("workflows"):
        parts.append(PUBLISH_WORKFLOWS)
    parts += [f"{k}：{json.dumps(v, ensure_ascii=False)}" for k, v in rest.items()]
    parts.append(f"変えたファイル：\n{given['files']}")
    parts.append(f"題：{json.dumps(given['title'], ensure_ascii=False)}")
    parts.append(f"{PUBLISH_BODY}\n{given['body']}")
    # Emoji and the wide space stay: they are readable, and allow nothing here.
    return visible("\n".join(parts), keep="\u3000\ufe0f")


def _bullets(name: str, lines: list[Any]) -> str:
    return f"{name}：\n" + "".join(f"- {' '.join(str(line).split())}\n" for line in lines)


def title(text: str) -> str:
    """For a title, which allows nothing: the wide space and emoji stay readable."""
    return visible(text, keep="\u3000\ufe0f")
