"""Settings read from the environment (once, when the app is created)."""

import os
from dataclasses import dataclass

PASSPHRASE_HASH_ENV = "SAYORI_INBOX_PASSPHRASE_HASH"
COOKIE_SECURE_ENV = "SAYORI_INBOX_COOKIE_SECURE"
ALLOWED_ORIGINS_ENV = "SAYORI_INBOX_ALLOWED_ORIGINS"
INTERNAL_TOKEN_ENV = "SAYORI_INBOX_INTERNAL_TOKEN"


@dataclass(frozen=True, repr=False)
class Settings:
    """`repr=False`: the values are secrets and must not reach a log through a repr."""

    passphrase_hash: str
    cookie_secure: bool
    allowed_origins: frozenset[str]
    internal_token: str


def load_settings() -> Settings:
    origins = os.environ.get(ALLOWED_ORIGINS_ENV, "").split(",")
    return Settings(
        passphrase_hash=os.environ.get(PASSPHRASE_HASH_ENV, "").strip(),
        cookie_secure=os.environ.get(COOKIE_SECURE_ENV, "").strip().lower() == "true",
        allowed_origins=frozenset(o.strip().rstrip("/") for o in origins if o.strip()),
        internal_token=os.environ.get(INTERNAL_TOKEN_ENV, "").strip(),
    )
