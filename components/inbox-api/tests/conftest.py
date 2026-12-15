import pytest
from fastapi.testclient import TestClient

from sayori_inbox.app import create_app


@pytest.fixture(autouse=True)
def _db_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SAYORI_INBOX_DB", str(tmp_path / "env.sqlite3"))


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "t.sqlite3")


@pytest.fixture
def client(db_path):
    return TestClient(create_app(db_path))
