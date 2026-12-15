"""Publishing one notification to ntfy."""

from . import transport
from .config import Config


class NtfyError(Exception):
    """The notification was not accepted (connection failure, timeout, or a status other
    than 200). The message has no response body."""


class NtfyClient:
    def __init__(self, config: Config) -> None:
        self._url = config.ntfy_url + "/"
        self._topic = config.ntfy_topic
        self._token = config.ntfy_token

    def send(self, title: str, message: str, click: str | None = None) -> None:
        payload = {"topic": self._topic, "title": title, "message": message}
        if click is not None:
            payload["click"] = click
        try:
            res = transport.request("POST", self._url, self._token, payload)
        except transport.TransportError as exc:
            raise NtfyError(str(exc)) from None
        if res.status != 200:
            raise NtfyError(f"status {res.status}")
