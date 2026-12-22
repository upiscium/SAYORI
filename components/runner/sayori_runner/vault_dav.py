"""Read and write the Vault on the WebDAV sync target, with conditional writes only.

Writes are `PUT` with `If-None-Match: *` (create) or `If-Match: <etag>` (replace), and `DELETE`
with `If-Match`, so a change the user made on a device is never overwritten with old content.
Writes are allowed only for `.md` files under `02-Task/` and `01-MonthlyNote/`.
Exception messages never hold the URL, the user, the password or file contents. No logging.
"""

import base64
import http.client
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

WRITABLE_PREFIXES = ("02-Task/", "01-MonthlyNote/")
WRITABLE_SUFFIX = ".md"
_DAV = "{DAV:}"
_PROPFIND_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<propfind xmlns="DAV:"><prop><resourcetype/><getetag/></prop></propfind>'
)


class VaultError(Exception):
    """The Vault request failed. The message holds no URL, user, password or file contents."""


class Conflict(VaultError):
    """The file changed (or exists, or is gone) since the caller last read it."""


class Unconfirmed(VaultError):
    """The write went through, but the new version of the file could not be read."""


@dataclass(frozen=True)
class File:
    data: bytes
    etag: str

    def __repr__(self) -> str:
        return f"File(<{len(self.data)} bytes>, etag={self.etag!r})"


@dataclass(frozen=True)
class Entry:
    path: str
    etag: str


@dataclass(frozen=True)
class _Response:
    status: int
    headers: Any
    body: bytes


_Found = list[tuple[str, bool, str | None]]
_Entries = list[Entry]
_Parts = list[str]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # urllib raises HTTPError for the 3xx; it ends as `VaultError("http 3xx")`


# ProxyHandler({}): never send the Vault password through a proxy named in the environment.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _check_path(path: str) -> list[str]:
    """The path's elements, or VaultError("bad path")."""
    if not isinstance(path, str) or not path or path.startswith("/"):
        raise VaultError("bad path")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        raise VaultError("bad path")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise VaultError("bad path")
    return parts


def _check_writable(path: str) -> list[str]:
    parts = _check_path(path)
    if not path.startswith(WRITABLE_PREFIXES) or not path.endswith(WRITABLE_SUFFIX):
        raise VaultError("write outside the allowed folders")
    return parts


def _strong_etag(value: str | None) -> str:
    if not value or value.startswith("W/"):
        raise VaultError("no strong etag")
    return value


class Vault:
    def __init__(self, base_url: str, user: str, password: str, timeout: float = 10.0) -> None:
        if not isinstance(base_url, str) or not base_url.lower().startswith(
            ("http://", "https://")
        ):
            raise VaultError("unsupported URL scheme")
        self._base = base_url.rstrip("/")
        self._base_path = urllib.parse.unquote(urllib.parse.urlsplit(self._base).path).rstrip("/")
        token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
        self._auth = f"Basic {token}"
        self._timeout = timeout

    def __repr__(self) -> str:
        return "Vault(<hidden>)"

    # --- reading ---

    def get(self, path: str) -> File | None:
        parts = _check_path(path)
        res = self._request("GET", parts)
        if res.status == 404:
            return None
        if res.status != 200:
            raise VaultError(f"http {res.status}")
        return File(res.body, _strong_etag(res.headers.get("ETag")))

    def list(self, directory: str) -> _Entries:
        """Every file below `directory` (recursively). `""` is the Vault root."""
        parts = [] if directory == "" else _check_path(directory.rstrip("/"))
        entries: _Entries = []
        seen: set[str] = set()
        pending = ["/".join(parts)]
        while pending:
            current = pending.pop(0)
            if current in seen:
                continue
            seen.add(current)
            found = self._propfind(current)
            if found is None:
                if current == "/".join(parts):
                    return []
                continue
            for rel, is_dir, etag in found:
                if rel == current:
                    continue
                if is_dir:
                    pending.append(rel)
                else:
                    entries.append(Entry(rel, _strong_etag(etag)))
        entries.sort(key=lambda e: e.path)
        return entries

    def _propfind(self, directory: str) -> _Found | None:
        parts = directory.split("/") if directory else []
        res = self._request(
            "PROPFIND",
            parts,
            body=_PROPFIND_BODY,
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            collection=True,
        )
        if res.status == 404:
            return None
        if res.status != 207:
            raise VaultError(f"http {res.status}")
        try:
            root = ET.fromstring(res.body)
        except ET.ParseError:
            raise VaultError("bad PROPFIND response") from None
        found: _Found = []
        for response in root.iter(f"{_DAV}response"):
            href = response.findtext(f"{_DAV}href")
            if href is None:
                continue
            rel = self._relative(href.strip())
            if rel is None:
                continue
            is_dir = response.find(f".//{_DAV}resourcetype/{_DAV}collection") is not None
            etag = response.findtext(f".//{_DAV}getetag")
            found.append((rel, is_dir, etag.strip() if etag is not None else None))
        return found

    def _relative(self, href: str) -> str | None:
        """The Vault-relative path of a PROPFIND href, or None when it is outside the Vault."""
        path = urllib.parse.unquote(urllib.parse.urlsplit(href).path)
        prefix = self._base_path + "/"
        if path.rstrip("/") == self._base_path:
            return ""
        if not path.startswith(prefix):
            return None
        return path[len(prefix) :].rstrip("/")

    # --- writing ---

    def create(self, path: str, data: bytes) -> str:
        parts = _check_writable(path)
        headers = {"If-None-Match": "*"}
        res = self._request("PUT", parts, body=data, headers=headers)
        if res.status == 409:
            for depth in range(1, len(parts)):
                mk = self._request("MKCOL", parts[:depth], collection=True)
                if mk.status not in (200, 201, 204, 405):
                    raise VaultError(f"http {mk.status}")
            res = self._request("PUT", parts, body=data, headers=headers)
        if res.status == 412:
            raise Conflict("the file already exists")
        if res.status not in (201, 204):
            raise VaultError(f"http {res.status}")
        return self._written_etag(parts)

    def replace(self, path: str, data: bytes, etag: str) -> str:
        parts = _check_writable(path)
        res = self._request("PUT", parts, body=data, headers={"If-Match": etag})
        if res.status == 412:
            raise Conflict("the file changed")
        if res.status not in (200, 201, 204):
            raise VaultError(f"http {res.status}")
        return self._written_etag(parts)

    def delete(self, path: str, etag: str) -> None:
        parts = _check_writable(path)
        res = self._request("DELETE", parts, headers={"If-Match": etag})
        if res.status == 412:
            raise Conflict("the file changed")
        if res.status == 404:
            raise Conflict("the file is gone")
        if res.status not in (200, 204):
            raise VaultError(f"http {res.status}")

    def _written_etag(self, parts: _Parts) -> str:
        """The version after a write that went through. When it cannot be read, the caller
        must still know that the file was written."""
        try:
            return self._head_etag(parts)
        except VaultError:
            raise Unconfirmed("written, but the new version could not be read") from None

    def _head_etag(self, parts: _Parts) -> str:
        res = self._request("HEAD", parts)
        if res.status != 200:
            raise VaultError(f"http {res.status}")
        return _strong_etag(res.headers.get("ETag"))

    # --- one request ---

    def _url(self, parts: _Parts, collection: bool) -> str:
        quoted = "/".join(urllib.parse.quote(part, safe="") for part in parts)
        url = f"{self._base}/{quoted}"
        if collection and parts:
            url += "/"
        return url

    def _request(
        self,
        method: str,
        parts: _Parts,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        collection: bool = False,
    ) -> _Response:
        all_headers = {"Authorization": self._auth}
        all_headers.update(headers or {})
        if body is not None:
            all_headers.setdefault("Content-Type", "application/octet-stream")
        try:
            req = urllib.request.Request(
                self._url(parts, collection), data=body, headers=all_headers, method=method
            )
            with _opener.open(req, timeout=self._timeout) as res:
                return _Response(res.status, res.headers, res.read())
        except urllib.error.HTTPError as exc:
            try:
                with exc:
                    return _Response(exc.code, exc.headers, exc.read())
            except (OSError, http.client.HTTPException):
                raise VaultError("connection failed") from None
        except (OSError, http.client.HTTPException, ValueError):
            # URLError and timeouts are OSError. ValueError: a URL urllib cannot parse.
            raise VaultError("connection failed") from None
