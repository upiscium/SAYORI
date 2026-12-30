"""What looks like it should not be in public: keys, addresses inside the network, people.

It goes by the form of a text, so it misses what has none (a name, a plan, a joke about someone).
The names of this owner's own hosts and places come from the settings, never from here: this file
is public.
"""

import ipaddress
import re
import unicodedata
from collections.abc import Iterable, Iterator

MOST = 10  # named to the owner; the rest is counted

# ASCII: else Japanese right beside an address is taken for a part of it.
KEYS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY|AGE-SECRET-KEY-|(?<![A-Za-z0-9])(?:gh[opsur]_\w{20,}"
    r"|github_pat_\w{20,}|glpat-[\w-]{16,}|sk-[\w-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|xox[a-z]-[\w-]{10,}|AIza[\w-]{30,}|ya29\.[\w-]{20,}|tskey-[\w-]{10,}|hskey-[\w-]{10,}"
    r"|npm_\w{30,}|hf_\w{30,}|tk_[a-z0-9]{29}(?![a-z0-9]))"
    r"|(?<![\w-])eyJ[\w-]{10,}\.[\w-]{10,}|(?<![\w.-])[\w-]{23,28}\.[\w-]{6}\.[\w-]{27,}"
    r"|hooks\.slack\.com/services/\w|/api/webhooks/\d"
    r"|://[^/\s:@{}$<>\"']{1,99}:[^/\s@{}$<>\"']{1,99}@|\b(?:Bearer|Basic) [\w.~+/=-]{16,}",
    re.ASCII,
)
# `password = "..."`: a text in quotes, or a value with a digit in it, as in an env file.
NAMED = re.compile(
    r"(?:passw(?:or)?d|passphrase|_pass|\bpass\b|pwd|secret|token|api[-_ ]?key|private[-_ ]?key"
    r"|credential|パスワード|合言葉|暗証番号)\w{0,20}[\"'`]?"
    r"\s{0,3}(?:=>|[:=])\s{0,3}(?:\"(?!\$)[^\"{}<>]{8,99}\"|'(?!\$)[^'{}<>]{8,99}'"
    r"|`(?=[^`]{0,99}\d)[^\s`{}<>]{8,99}`"
    r"|(?=[^\s\"']{0,99}\d)[^\s\"'(\[{<$`,;)]{8,}(?![(\[]))"
    # Names that are often no secret: with a digit in the value only.
    r"|(?:[a-z0-9][-_]key|\bauth)[\"'`]?\s{0,3}(?:=>|[:=])\s{0,3}[\"'`]?"
    r"(?=[^\s\"'`]{0,99}\d)[^\s\"'(\[{<$`,;)]{8,}(?![(\[])"
    r"|<(?:\w{0,20}(?:passw(?:or)?d|secret|token|key))>\s{0,3}[^<>{}\s]{6,99}\s{0,3}</",
    re.IGNORECASE | re.ASCII,
)
RANDOM = re.compile(r"(?<![\w+/-])[A-Za-z0-9+/_-]{32,}={0,2}(?![\w+/-])", re.ASCII)
V4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\d)", re.ASCII)
V6 = re.compile(r"(?<![\w:.])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])", re.ASCII)
MAC = re.compile(
    r"(?<![\w:-])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}(?![\w:-])", re.ASCII
)
HOST = re.compile(  # after `//` too, and not a file: `~/.local`, `a/b.local`
    r"(?:(?<![\w./$-])|(?<=//))[A-Za-z0-9][A-Za-z0-9-]{0,62}(?:\.[A-Za-z0-9-]{1,63}){0,5}"
    r"\.(?:local|lan|internal|intranet|home\.arpa|localdomain|ts\.net)(?![\w(-]|\.\w)",
    re.ASCII,
)
HOME = re.compile(
    r"(?:/home/|[/\\]Users[/\\]{1,2})(?!(?:user|you|me|runner)\b)[A-Za-z_][\w.-]*", re.ASCII
)
MAIL = re.compile(r"[\w.+-]{1,64}@((?:[\w-]{1,63}\.){1,6}[A-Za-z]{2,24})(?![\w-])", re.ASCII)
PHONE = re.compile(r"(?<![\w-])(?:0\d{1,4}-\d{1,4}-\d{3,4}|\+81[\d -]{9,13})(?![\w-])", re.ASCII)

# What stands for one character: the `n` of `\\n` is no part of the word behind it.
ESCAPED = re.compile(r"\\(?:[abefnrtv0]|x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4})|%[0-9A-Fa-f]{2}")

EXAMPLES = ("203.0.113.0/24", "198.51.100.0/24", "192.0.2.0/24", "2001:db8::/32")
OPEN_MAIL = re.compile(
    r"(?:^|\.)(?:example(?:\.\w+)?|invalid|test|localhost|service|users\.noreply\.github\.com)$"
)
KNOWN_MAIL = ("noreply@anthropic.com", "git@github.com")


def _is_random(text: str) -> bool:
    """Letters of both kinds and digits all through: a key, and not a path or a long name."""
    kinds = (str.isupper, str.islower, str.isdigit)
    return all(sum(map(kind, text)) >= len(text) / 12 for kind in kinds)


def _is_inside(text: str) -> bool:
    try:
        place = ipaddress.ip_address(text)
    except ValueError:
        return False
    if place.is_loopback or place.is_unspecified or place.is_multicast:
        return False
    return not any(place in ipaddress.ip_network(net) for net in EXAMPLES)


def _in(line: str, hidden: re.Pattern[str] | None) -> Iterator[tuple[str, str]]:
    keys = [m[0] for m in KEYS.finditer(line)]
    keys = keys or [m[0] for m in NAMED.finditer(line)]
    keys = keys or [m[0] for m in RANDOM.finditer(line) if _is_random(m[0])]
    for key in keys:
        yield "鍵", key
    six = [m for m in V6.finditer(line) if re.search(r"[0-9A-Fa-f]{3}", m[0])]  # not `a::b`
    for m in (*V4.finditer(line), *six):
        if _is_inside(m[0]):
            yield "アドレス", m[0]
    for m in (*MAC.finditer(line), *HOST.finditer(line)):
        yield "内部のアドレス", m[0]
    for m in HOME.finditer(line):
        yield "利用者の名前", m[0]
    for m in MAIL.finditer(line):
        if not OPEN_MAIL.search(m[1].lower()) and m[0].lower() not in KNOWN_MAIL:
            yield "メールアドレス", m[0]
    for m in PHONE.finditer(line):
        yield "電話番号", m[0]
    if hidden is not None:
        if hidden.search(line):
            yield "設定で隠すと決めた言葉", ""


def _part(text: str) -> str:
    """Enough to find it by, and not enough to use it."""
    return f" {text[:4]}…（{len(text)} 字）" if text else ""


def _words(hidden: Iterable[str]) -> re.Pattern[str] | None:
    """As words of their own: a short name of a host is part of many others."""
    words = [re.escape(unicodedata.normalize("NFKC", w)) for w in hidden]
    if not words:
        return None
    return re.compile(rf"(?<![A-Za-z0-9])(?:{'|'.join(words)})(?![A-Za-z0-9])", re.IGNORECASE)


def find(texts: Iterable[tuple[str, str]], hidden: Iterable[str]) -> list[str]:
    """`texts`: (where it is, one line). Each kind is named once for a place."""
    words, out = _words(hidden), {}
    for where, line in texts:
        plain = unicodedata.normalize("NFKC", line)
        plain = "".join(c for c in plain if unicodedata.category(c) != "Cf")
        for seen in dict.fromkeys((plain, ESCAPED.sub(" ", plain))):
            for kind, text in _in(seen, words):
                out.setdefault(f"{where}：{kind}らしいもの", _part(text))
    found = [f"{what}{part}" for what, part in out.items()]
    return found[:MOST] + ([f"ほか {len(found) - MOST} か所"] if len(found) > MOST else [])
