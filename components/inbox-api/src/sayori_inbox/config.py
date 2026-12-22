"""Settings read from the environment (once, when the app is created)."""

import os
from dataclasses import dataclass

PASSPHRASE_HASH_ENV = "SAYORI_INBOX_PASSPHRASE_HASH"
COOKIE_SECURE_ENV = "SAYORI_INBOX_COOKIE_SECURE"
ALLOWED_ORIGINS_ENV = "SAYORI_INBOX_ALLOWED_ORIGINS"
INTERNAL_TOKEN_ENV = "SAYORI_INBOX_INTERNAL_TOKEN"
MUSE_TOKEN_ENV = "SAYORI_MUSE_TOKEN"
MUSE_REQUESTS_ENV = "SAYORI_MUSE_REQUESTS"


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
    )
