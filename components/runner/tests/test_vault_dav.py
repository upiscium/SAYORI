import base64
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest import mock
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

from sayori_runner.vault_dav import Conflict, Entry, File, Unconfirmed, Vault, VaultError, _Response

USER = "vault-user-x"
PASSWORD = "s3cret-pass-y"
ROOT = "/dav"
JP_PATH = "02-Task/2026/12/20261222-080000-000-牛乳 を買う #1.md"


class FakeDav:
    """A small in-memory WebDAV server under `/dav/`, with strong ETags like Apache."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}
        self.dirs: set[str] = {""}
        self.requests: list[dict[str, Any]] = []
        self.counter = 0
        self.force_status: int | None = None
        self.weak = False
        self.no_etag = False
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                record = {
                    "method": self.command,
                    "path": self.path,
                    "headers": dict(self.headers.items()),
                    "body": raw,
                }
                with fake.lock:
                    fake.requests.append(record)
                    status, body, headers = fake.respond(record)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = do_HEAD = do_PUT = do_DELETE = do_MKCOL = do_PROPFIND = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}{ROOT}"
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    # --- state helpers ---

    def put_file(self, path: str, data: bytes) -> str:
        parts = path.split("/")
        for depth in range(1, len(parts)):
            self.dirs.add("/".join(parts[:depth]))
        self.files[path] = data
        self.counter += 1
        self.etags[path] = f'"etag-{self.counter}"'
        return self.etags[path]

    def _etag_header(self, path: str) -> dict[str, str]:
        if self.no_etag:
            return {}
        etag = self.etags[path]
        return {"ETag": f"W/{etag}" if self.weak else etag}

    # --- the server ---

    def respond(self, r: dict[str, Any]) -> tuple[int, bytes, dict[str, str]]:
        if self.force_status is not None:
            return self.force_status, b"", {}
        raw_path = urlsplit(r["path"]).path
        if not raw_path.startswith(ROOT + "/") and raw_path != ROOT:
            return 404, b"", {}
        path = unquote(raw_path[len(ROOT) :]).strip("/")
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        method = r["method"]
        h = r["headers"]
        if method in ("GET", "HEAD"):
            if path not in self.files:
                return 404, b"", {}
            return 200, self.files[path], self._etag_header(path)
        if method == "PUT":
            if parent not in self.dirs:
                return 409, b"", {}
            if h.get("If-None-Match") == "*" and path in self.files:
                return 412, b"", {}
            if "If-Match" in h and self.etags.get(path) != h["If-Match"]:
                return 412, b"", {}
            existed = path in self.files
            self.put_file(path, r["body"])
            return (204 if existed else 201), b"", {}
        if method == "DELETE":
            if path not in self.files:
                return 404, b"", {}
            if "If-Match" in h and self.etags[path] != h["If-Match"]:
                return 412, b"", {}
            del self.files[path]
            del self.etags[path]
            return 204, b"", {}
        if method == "MKCOL":
            if path in self.dirs or path in self.files:
                return 405, b"", {}
            if parent not in self.dirs:
                return 409, b"", {}
            self.dirs.add(path)
            return 201, b"", {}
        if method == "PROPFIND":
            if path not in self.dirs:
                return 404, b"", {}
            return 207, self._multistatus(path), {"Content-Type": "application/xml"}
        return 405, b"", {}

    def _href(self, path: str, is_dir: bool) -> str:
        quoted = "/".join(quote(p, safe="") for p in path.split("/")) if path else ""
        href = f"{ROOT}/{quoted}" if quoted else f"{ROOT}/"
        if is_dir and quoted:
            href += "/"
        return href

    def _multistatus(self, directory: str) -> bytes:
        prefix = directory + "/" if directory else ""
        out = ['<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:">']

        def add(path: str, is_dir: bool) -> None:
            rtype = "<D:collection/>" if is_dir else ""
            etag = "" if is_dir else f"<D:getetag>{escape(self._entry_etag(path))}</D:getetag>"
            out.append(
                f"<D:response><D:href>{escape(self._href(path, is_dir))}</D:href>"
                f"<D:propstat><D:prop><D:resourcetype>{rtype}</D:resourcetype>{etag}"
                "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
            )

        add(directory, True)
        for d in sorted(self.dirs):
            if d and d.startswith(prefix) and "/" not in d[len(prefix) :]:
                add(d, True)
        for f in sorted(self.files):
            if f.startswith(prefix) and "/" not in f[len(prefix) :]:
                add(f, False)
        out.append("</D:multistatus>")
        return "".join(out).encode("utf-8")

    def _entry_etag(self, path: str) -> str:
        etag = self.etags[path]
        return f"W/{etag}" if self.weak else etag


class VaultTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.dav = FakeDav()
        self.addCleanup(self.dav.close)
        self.vault = Vault(self.dav.url, USER, PASSWORD, timeout=5.0)

    def methods(self) -> list[str]:
        return [r["method"] for r in self.dav.requests]

    def assert_no_secret(self, exc: BaseException) -> None:
        for text in (str(exc), repr(exc)):
            for secret in (USER, PASSWORD, "127.0.0.1", "http", ROOT):
                if secret == "http":
                    self.assertNotIn("http://", text)
                    continue
                self.assertNotIn(secret, text)


class GetTest(VaultTestBase):
    def test_200_returns_data_and_etag(self) -> None:
        etag = self.dav.put_file("02-Task/a.md", b"hello")
        self.assertEqual(self.vault.get("02-Task/a.md"), File(b"hello", etag))

    def test_404_returns_none(self) -> None:
        self.assertIsNone(self.vault.get("02-Task/missing.md"))

    def test_missing_etag_raises(self) -> None:
        self.dav.put_file("02-Task/a.md", b"x")
        self.dav.no_etag = True
        with self.assertRaises(VaultError) as cm:
            self.vault.get("02-Task/a.md")
        self.assertEqual(str(cm.exception), "no strong etag")

    def test_weak_etag_raises(self) -> None:
        self.dav.put_file("02-Task/a.md", b"x")
        self.dav.weak = True
        with self.assertRaises(VaultError) as cm:
            self.vault.get("02-Task/a.md")
        self.assertEqual(str(cm.exception), "no strong etag")

    def test_bad_paths_send_nothing(self) -> None:
        for path in ("", "/a.md", "a//b.md", "./a.md", "a/../b.md", "a\x00.md", "a\x1f", "a\x7f"):
            with self.subTest(path=path), self.assertRaises(VaultError) as cm:
                self.vault.get(path)
            self.assertEqual(str(cm.exception), "bad path")
        self.assertEqual(self.dav.requests, [])


class AuthTest(VaultTestBase):
    def test_every_request_has_basic_auth(self) -> None:
        etag = self.dav.put_file("02-Task/a.md", b"x")
        self.vault.get("02-Task/a.md")
        self.vault.list("02-Task")
        etag = self.vault.replace("02-Task/a.md", b"y", etag)
        self.vault.create("02-Task/new/deep/b.md", b"z")
        self.vault.delete("02-Task/a.md", etag)
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        self.assertEqual(set(self.methods()), {"GET", "PROPFIND", "PUT", "HEAD", "MKCOL", "DELETE"})
        for r in self.dav.requests:
            with self.subTest(method=r["method"], path=r["path"]):
                self.assertEqual(r["headers"].get("Authorization"), expected)

    def test_repr_of_vault_hides_credentials(self) -> None:
        self.assert_no_secret(Exception(repr(self.vault)))


class PathEncodingTest(VaultTestBase):
    def test_japanese_space_hash_are_encoded_per_element(self) -> None:
        self.vault.create(JP_PATH, b"milk")
        puts = [r for r in self.dav.requests if r["method"] == "PUT"]
        expected = ROOT + "/" + "/".join(quote(p, safe="") for p in JP_PATH.split("/"))
        self.assertTrue(puts)
        for r in puts:
            self.assertEqual(r["path"], expected)
        self.assertIn("%20", expected)
        self.assertIn("%23", expected)
        self.assertNotIn(" ", expected)
        self.assertEqual(self.dav.files[JP_PATH], b"milk")
        entries = self.vault.list("02-Task")
        self.assertEqual([e.path for e in entries], [JP_PATH])
        self.assertEqual(self.vault.get(JP_PATH).data, b"milk")


class ListTest(VaultTestBase):
    def test_deep_files_and_no_folders(self) -> None:
        e1 = self.dav.put_file("02-Task/a.md", b"1")
        e2 = self.dav.put_file("02-Task/2026/12/b.md", b"2")
        e3 = self.dav.put_file("02-Task/2026/12/x/y/c.md", b"3")
        self.dav.put_file("03-Workspace/z.md", b"4")
        self.dav.dirs.add("02-Task/empty")
        entries = self.vault.list("02-Task")
        self.assertEqual(
            entries,
            [
                Entry("02-Task/2026/12/b.md", e2),
                Entry("02-Task/2026/12/x/y/c.md", e3),
                Entry("02-Task/a.md", e1),
            ],
        )
        self.assertTrue(all(r["headers"].get("Depth") == "1" for r in self.dav.requests))

    def test_missing_folder_is_empty(self) -> None:
        self.assertEqual(self.vault.list("01-MonthlyNote"), [])

    def test_weak_etag_raises(self) -> None:
        self.dav.put_file("02-Task/a.md", b"1")
        self.dav.weak = True
        with self.assertRaises(VaultError) as cm:
            self.vault.list("02-Task")
        self.assertEqual(str(cm.exception), "no strong etag")


class CreateTest(VaultTestBase):
    def test_sends_if_none_match_and_returns_etag(self) -> None:
        self.dav.dirs.add("02-Task")
        etag = self.vault.create("02-Task/a.md", b"new")
        put = next(r for r in self.dav.requests if r["method"] == "PUT")
        self.assertEqual(put["headers"].get("If-None-Match"), "*")
        self.assertEqual(etag, self.dav.etags["02-Task/a.md"])
        self.assertEqual(self.dav.files["02-Task/a.md"], b"new")

    def test_existing_file_is_conflict(self) -> None:
        self.dav.put_file("02-Task/a.md", b"old")
        with self.assertRaises(Conflict):
            self.vault.create("02-Task/a.md", b"new")
        self.assertEqual(self.dav.files["02-Task/a.md"], b"old")

    def test_missing_parents_are_made_top_down_then_one_retry(self) -> None:
        etag = self.vault.create("02-Task/2026/12/a.md", b"new")
        self.assertEqual(self.methods(), ["PUT", "MKCOL", "MKCOL", "MKCOL", "PUT", "HEAD"])
        mkcols = [unquote(r["path"]) for r in self.dav.requests if r["method"] == "MKCOL"]
        self.assertEqual(
            mkcols, [f"{ROOT}/02-Task/", f"{ROOT}/02-Task/2026/", f"{ROOT}/02-Task/2026/12/"]
        )
        self.assertEqual(etag, self.dav.etags["02-Task/2026/12/a.md"])

    def test_existing_parent_405_continues(self) -> None:
        self.dav.dirs.add("02-Task")
        self.vault.create("02-Task/2026/a.md", b"new")
        self.assertEqual(self.methods(), ["PUT", "MKCOL", "MKCOL", "PUT", "HEAD"])
        self.assertEqual(self.dav.files["02-Task/2026/a.md"], b"new")

    def test_second_409_is_not_retried(self) -> None:
        original = self.dav.respond

        def always_409(r: dict[str, Any]) -> tuple[int, bytes, dict[str, str]]:
            if r["method"] == "PUT":
                return 409, b"", {}
            return original(r)

        self.dav.respond = always_409  # type: ignore[method-assign]
        with self.assertRaises(VaultError) as cm:
            self.vault.create("02-Task/a.md", b"new")
        self.assertEqual(str(cm.exception), "http 409")
        self.assertEqual(self.methods().count("PUT"), 2)


class ReplaceDeleteTest(VaultTestBase):
    def test_replace_sends_if_match_and_returns_new_etag(self) -> None:
        etag = self.dav.put_file("01-MonthlyNote/2026-12.md", b"old")
        new = self.vault.replace("01-MonthlyNote/2026-12.md", b"new", etag)
        put = next(r for r in self.dav.requests if r["method"] == "PUT")
        self.assertEqual(put["headers"].get("If-Match"), etag)
        self.assertNotEqual(new, etag)
        self.assertEqual(new, self.dav.etags["01-MonthlyNote/2026-12.md"])
        self.assertEqual(self.dav.files["01-MonthlyNote/2026-12.md"], b"new")

    def test_replace_412_is_conflict_and_keeps_content(self) -> None:
        self.dav.put_file("02-Task/a.md", b"from obsidian")
        with self.assertRaises(Conflict):
            self.vault.replace("02-Task/a.md", b"stale", '"old-etag"')
        put = next(r for r in self.dav.requests if r["method"] == "PUT")
        self.assertEqual(put["headers"].get("If-Match"), '"old-etag"')
        self.assertEqual(self.dav.files["02-Task/a.md"], b"from obsidian")

    def test_delete_sends_if_match(self) -> None:
        etag = self.dav.put_file("02-Task/a.md", b"x")
        self.vault.delete("02-Task/a.md", etag)
        self.assertEqual(self.dav.requests[0]["headers"].get("If-Match"), etag)
        self.assertNotIn("02-Task/a.md", self.dav.files)

    def test_delete_412_is_conflict_and_keeps_content(self) -> None:
        self.dav.put_file("02-Task/a.md", b"x")
        with self.assertRaises(Conflict):
            self.vault.delete("02-Task/a.md", '"old-etag"')
        self.assertEqual(self.dav.requests[0]["headers"].get("If-Match"), '"old-etag"')
        self.assertEqual(self.dav.files["02-Task/a.md"], b"x")

    def test_delete_404_is_conflict(self) -> None:
        with self.assertRaises(Conflict):
            self.vault.delete("02-Task/a.md", '"e"')

    def test_conflict_is_vault_error(self) -> None:
        self.assertTrue(issubclass(Conflict, VaultError))


class WritableFoldersTest(VaultTestBase):
    def test_outside_paths_send_nothing(self) -> None:
        bad = [
            "03-Workspace/a.md",
            "02-Task/a.txt",
            "02-Task/../x.md",
            "/02-Task/a.md",
            "98-System/a.md",
        ]
        for path in bad:
            with self.subTest(path=path):
                with self.assertRaises(VaultError):
                    self.vault.create(path, b"x")
                with self.assertRaises(VaultError):
                    self.vault.replace(path, b"x", '"e"')
                with self.assertRaises(VaultError):
                    self.vault.delete(path, '"e"')
        self.assertEqual(self.dav.requests, [])


class FailureTest(VaultTestBase):
    def test_500_is_vault_error_without_secrets(self) -> None:
        self.dav.force_status = 500
        calls = [
            lambda: self.vault.get("02-Task/a.md"),
            lambda: self.vault.list("02-Task"),
            lambda: self.vault.create("02-Task/a.md", b"secret body"),
            lambda: self.vault.replace("02-Task/a.md", b"secret body", '"e"'),
            lambda: self.vault.delete("02-Task/a.md", '"e"'),
        ]
        for call in calls:
            with self.assertRaises(VaultError) as cm:
                call()
            self.assertEqual(str(cm.exception), "http 500")
            self.assert_no_secret(cm.exception)
            self.assertNotIn("secret body", repr(cm.exception))

    def test_unreachable_port_is_vault_error_without_secrets(self) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        vault = Vault(f"http://127.0.0.1:{port}{ROOT}", USER, PASSWORD, timeout=2.0)
        with self.assertRaises(VaultError) as cm:
            vault.get("02-Task/a.md")
        self.assertEqual(str(cm.exception), "connection failed")
        self.assert_no_secret(cm.exception)

    def test_unsupported_scheme(self) -> None:
        for url in ("ftp://example.invalid/dav", "file:///tmp/x", "example.invalid/dav", ""):
            with self.subTest(url=url), self.assertRaises(VaultError) as cm:
                Vault(url, USER, PASSWORD)
            self.assertEqual(str(cm.exception), "unsupported URL scheme")

    def test_https_is_accepted(self) -> None:
        Vault("https://example.invalid/dav", USER, PASSWORD)


if __name__ == "__main__":
    unittest.main()


class UnconfirmedTest(unittest.TestCase):
    """A write that went through must not look like one that did not."""

    def test_a_write_whose_version_cannot_be_read_is_unconfirmed(self) -> None:
        sent: list[str] = []

        def request(method: str, parts: Any, **_: Any) -> Any:
            sent.append(method)
            return _Response(201 if method == "PUT" else 500, {}, b"")

        vault = Vault("https://example.invalid/dav", "u", "p")
        with mock.patch.object(vault, "_request", side_effect=request):
            with self.assertRaises(Unconfirmed):
                vault.create("02-Task/a.md", b"x")
            with self.assertRaises(Unconfirmed):
                vault.replace("02-Task/a.md", b"x", '"e"')
        self.assertEqual(sent, ["PUT", "HEAD", "PUT", "HEAD"])
        self.assertTrue(issubclass(Unconfirmed, VaultError))
