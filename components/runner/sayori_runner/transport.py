"""One HTTP request: JSON in, status and body out. No redirects, no retries, 10 s timeout."""

import http.client
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

TIMEOUT_SECONDS = 10.0


class TransportError(Exception):
    """No HTTP response arrived (connection failure or timeout). The message has no URL."""


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes

    def json(self) -> Any:
        """The body as JSON. Raises ValueError when it is not JSON."""
        return json.loads(self.body.decode("utf-8"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        # None makes urllib raise HTTPError for the 3xx, which `request` returns as it is.
        return None


# ProxyHandler({}): inbox-api and ntfy are on this host; never send the tokens through a proxy
# named in the environment.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def request(method: str, url: str, token: str, payload: Any = None) -> Response:
    if not url.lower().startswith(("http://", "https://")):
        raise TransportError("unsupported URL scheme")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with _opener.open(req, timeout=TIMEOUT_SECONDS) as res:
            return Response(res.status, res.read())
    except urllib.error.HTTPError as exc:
        try:
            with exc:
                return Response(exc.code, exc.read())
        except (OSError, http.client.HTTPException) as inner:
            raise TransportError(_reason(inner)) from None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # URLError is an OSError. ValueError: a URL that urllib cannot parse.
        raise TransportError(_reason(exc)) from None


def _reason(exc: BaseException) -> str:
    inner = getattr(exc, "reason", None)
    if isinstance(exc, TimeoutError) or isinstance(inner, TimeoutError):
        return "timed out"
    return "connection failed"
