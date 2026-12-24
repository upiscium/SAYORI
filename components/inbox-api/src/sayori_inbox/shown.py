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


def visible(text: str) -> str:
    """Write what nobody sees, and what turns the text around, as `⟦U+202E⟧`."""

    def one(char: str) -> str:
        if char in " \n\t":
            return char
        hidden = unicodedata.category(char) in _CATEGORIES or ord(char) in _OTHERS
        return f"⟦U+{ord(char):04X}⟧" if hidden else char

    return "".join(map(one, text))


def operation(tool: str, tool_input: dict[str, Any]) -> str:
    """Bash reads as a command; every other tool as the values it is called with."""
    if tool != "Bash" or not isinstance(tool_input.get("command"), str):
        return visible(json.dumps(tool_input, ensure_ascii=False, indent=2))
    rest = dict(tool_input)
    parts = [rest.pop("command")]
    note = rest.pop("description") if isinstance(rest.get("description"), str) else None
    if rest:
        parts.append(json.dumps(rest, ensure_ascii=False, indent=2))
    if note is not None:
        parts.append(f"（作業役の説明：{note}）")
    return visible("\n\n".join(parts))
