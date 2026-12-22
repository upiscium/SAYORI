import pytest
from fastapi.testclient import TestClient

from sayori_inbox.app import create_app
from sayori_inbox.passphrase import hash_passphrase

PASSPHRASE = "PASSPHRASE-MARKER-open sesame"
INTERNAL_TOKEN = "INTERNAL-TOKEN-MARKER-0123456789"
ORIGIN = "http://inbox.test"
# A cheap scrypt cost, so the suite stays fast. The real cost is checked through the CLI test.
PASSPHRASE_HASH = hash_passphrase(PASSPHRASE, n=2**4)
INTERNAL = {"Authorization": f"Bearer {INTERNAL_TOKEN}"}
BROWSER = {"Origin": ORIGIN}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYORI_INBOX_DB", str(tmp_path / "env.sqlite3"))
    monkeypatch.setenv("SAYORI_INBOX_PASSPHRASE_HASH", PASSPHRASE_HASH)
    monkeypatch.setenv("SAYORI_INBOX_ALLOWED_ORIGINS", f"{ORIGIN}, http://other.test")
    monkeypatch.setenv("SAYORI_INBOX_INTERNAL_TOKEN", INTERNAL_TOKEN)
    monkeypatch.delenv("SAYORI_INBOX_COOKIE_SECURE", raising=False)
    monkeypatch.delenv("SAYORI_MUSE_REQUESTS", raising=False)


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "t.sqlite3")


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def anon(db_path, clock):
    """A client with no session, no Origin and no internal key."""
    return TestClient(create_app(db_path, clock=clock))


@pytest.fixture
def client(db_path, clock):
    """A logged-in browser that also carries the internal key (for the #11 tests)."""
    c = TestClient(create_app(db_path, clock=clock), headers={**BROWSER, **INTERNAL})
    assert c.post("/api/session", json={"passphrase": PASSPHRASE}).status_code == 204
    return c
