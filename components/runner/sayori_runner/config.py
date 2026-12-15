"""Settings, read from environment variables."""

from collections.abc import Mapping
from dataclasses import dataclass, field

DEFAULT_INBOX_URL = "http://127.0.0.1:8400"
DEFAULT_NTFY_URL = "http://127.0.0.1:3401"
DEFAULT_NTFY_TOPIC = "sayori"

REQUIRED = ("SAYORI_INBOX_INTERNAL_TOKEN", "SAYORI_PUBLIC_URL", "SAYORI_NTFY_TOKEN")
# Needed by `digest` only (`watchdog` and `notify` never call GitHub).
REQUIRED_FOR_DIGEST = ("SAYORI_GITHUB_OWNER",)


class ConfigError(Exception):
    """Required variables are missing. `missing` holds their names (never their values)."""

    def __init__(self, missing: list[str]) -> None:
        super().__init__("missing: " + ", ".join(missing))
        self.missing = missing


@dataclass(frozen=True)
class Config:
    inbox_url: str
    public_url: str
    ntfy_url: str
    ntfy_topic: str
    # repr=False: the secrets must not show up when a Config is printed or logged.
    inbox_token: str = field(repr=False)
    ntfy_token: str = field(repr=False)
    github_owner: str = ""  # empty unless the command is `digest`


def _get(env: Mapping[str, str], name: str, default: str = "") -> str:
    """An unset or blank variable counts as not given."""
    return env.get(name, "").strip() or default


def load(env: Mapping[str, str], *, digest: bool = False) -> Config:
    """`digest`: the settings are for the `digest` command, which also needs the owner."""
    required = REQUIRED + (REQUIRED_FOR_DIGEST if digest else ())
    missing = [name for name in required if not _get(env, name)]
    if missing:
        raise ConfigError(missing)
    return Config(
        inbox_url=_get(env, "SAYORI_INBOX_URL", DEFAULT_INBOX_URL).rstrip("/"),
        public_url=_get(env, "SAYORI_PUBLIC_URL").rstrip("/"),
        ntfy_url=_get(env, "SAYORI_NTFY_URL", DEFAULT_NTFY_URL).rstrip("/"),
        ntfy_topic=_get(env, "SAYORI_NTFY_TOPIC", DEFAULT_NTFY_TOPIC),
        inbox_token=_get(env, "SAYORI_INBOX_INTERNAL_TOKEN"),
        ntfy_token=_get(env, "SAYORI_NTFY_TOKEN"),
        github_owner=_get(env, "SAYORI_GITHUB_OWNER"),
    )
