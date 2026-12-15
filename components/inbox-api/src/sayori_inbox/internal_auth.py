"""Shared-key check for `/internal/*`."""

import hmac


def check_bearer(authorization: str | None, expected: str) -> bool:
    """True when the header is `Bearer <key>` and the key equals `expected` (constant time)."""
    if not expected or not authorization:
        return False
    scheme, _, given = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(given.strip().encode("utf-8"), expected.encode("utf-8"))
