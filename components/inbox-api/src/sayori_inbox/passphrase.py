"""Passphrase hashing (scrypt).

`python -m sayori_inbox.passphrase` reads a passphrase from standard input and prints the
one-line hash to put in `SAYORI_INBOX_PASSPHRASE_HASH`.

Format: `scrypt:<n>:<r>:<p>:<salt hex>:<hash hex>`. It has no `$`, so it can be written in
an env file or a compose file as is.
"""

import hashlib
import hmac
import secrets
import sys

SCHEME = "scrypt"
N = 2**15
R = 8
P = 1
SALT_BYTES = 16
MAX_PASSPHRASE_CHARS = 1024


def _scrypt(passphrase: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=dklen,
        maxmem=128 * n * r + 128 * r * p + (1 << 20),
    )


def hash_passphrase(passphrase: str, *, n: int = N, r: int = R, p: int = P) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(passphrase, salt, n, r, p, 32)
    return f"{SCHEME}:{n}:{r}:{p}:{salt.hex()}:{digest.hex()}"


def _parse(encoded: str) -> tuple[int, int, int, bytes, bytes] | None:
    parts = encoded.split(":")
    if len(parts) != 6 or parts[0] != SCHEME:
        return None
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt, digest = bytes.fromhex(parts[4]), bytes.fromhex(parts[5])
    except ValueError:
        return None
    if n < 2 or n & (n - 1) or r < 1 or p < 1 or not salt or not digest:
        return None
    return n, r, p, salt, digest


def is_usable(encoded: str) -> bool:
    """True when `encoded` is a hash this module can check against."""
    return _parse(encoded) is not None


def verify_passphrase(passphrase: str, encoded: str) -> bool:
    parsed = _parse(encoded)
    if parsed is None or len(passphrase) > MAX_PASSPHRASE_CHARS:
        return False
    n, r, p, salt, expected = parsed
    try:
        actual = _scrypt(passphrase, salt, n, r, p, len(expected))
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)


def main() -> int:
    passphrase = sys.stdin.readline().rstrip("\r\n")
    if not passphrase:
        print("passphrase is empty", file=sys.stderr)
        return 1
    if len(passphrase) > MAX_PASSPHRASE_CHARS:
        print(f"passphrase is longer than {MAX_PASSPHRASE_CHARS} characters", file=sys.stderr)
        return 1
    print(hash_passphrase(passphrase))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
