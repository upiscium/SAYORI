"""Settings read from the environment (once, when the app is created)."""

import logging
import os
import re
from dataclasses import dataclass, field

PASSPHRASE_HASH_ENV = "SAYORI_INBOX_PASSPHRASE_HASH"
COOKIE_SECURE_ENV = "SAYORI_INBOX_COOKIE_SECURE"
ALLOWED_ORIGINS_ENV = "SAYORI_INBOX_ALLOWED_ORIGINS"
INTERNAL_TOKEN_ENV = "SAYORI_INBOX_INTERNAL_TOKEN"
MUSE_TOKEN_ENV = "SAYORI_MUSE_TOKEN"
MUSE_REQUESTS_ENV = "SAYORI_MUSE_REQUESTS"
HOST_TOKENS_ENV = "SAYORI_HOST_TOKENS"

HOST_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
HOST_TOKEN_MIN = 32  # characters; there is no limit on wrong tries, so it must not be guessable

logger = logging.getLogger(__name__)


@dataclass(frozen=True, repr=False)
class Settings:
    """`repr=False`: the values are secrets and must not reach a log through a repr."""

    passphrase_hash: str
    cookie_secure: bool
    allowed_origins: frozenset[str]
    internal_token: str
    # What 澪 (Muse) presents on `/muse/*`. Empty: that way in is closed.
    muse_token: str = ""
    # Whether 澪 may ask on the human's behalf (`/muse/requests*`). Off unless set to `true`.
    muse_requests: bool = False
    # Host name -> what that host presents on `/hosts/*`. Empty: that way in is closed.
    host_tokens: dict[str, str] = field(default_factory=dict)


def _host_tokens(text: str, others: set[str]) -> dict[str, str]:
    """`name=token,name=token`. A pair that is broken, or whose token is used anywhere else,
    is left out: a token must say which host it is, and open nothing more."""
    pairs = [part.strip().partition("=") for part in text.split(",") if part.strip()]
    given = [(name.strip(), token.strip()) for name, _, token in pairs]
    names, tokens = [n for n, _ in given], [t for _, t in given]
    found = {}
    for place, (name, token) in enumerate(given, 1):
        if (
            HOST_NAME.fullmatch(name)
            and len(token) >= HOST_TOKEN_MIN
            and token not in others
            and names.count(name) == 1
            and tokens.count(token) == 1
        ):
            found[name] = token
        else:
            logger.warning("%s: entry %d is not usable and is left out", HOST_TOKENS_ENV, place)
    return found


def load_settings() -> Settings:
    origins = os.environ.get(ALLOWED_ORIGINS_ENV, "").split(",")
    internal_token = os.environ.get(INTERNAL_TOKEN_ENV, "").strip()
    muse_token = os.environ.get(MUSE_TOKEN_ENV, "").strip()
    return Settings(
        passphrase_hash=os.environ.get(PASSPHRASE_HASH_ENV, "").strip(),
        cookie_secure=os.environ.get(COOKIE_SECURE_ENV, "").strip().lower() == "true",
        allowed_origins=frozenset(o.strip().rstrip("/") for o in origins if o.strip()),
        internal_token=internal_token,
        # The same value as the internal token would let 澪 in everywhere: treat it as not set.
        muse_token="" if muse_token == internal_token else muse_token,
        muse_requests=os.environ.get(MUSE_REQUESTS_ENV, "").strip().lower() == "true",
        host_tokens=_host_tokens(os.environ.get(HOST_TOKENS_ENV, ""), {internal_token, muse_token}),
    )
