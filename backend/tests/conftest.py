"""Shared fixtures: an app instance on a throw-away database, demo seeding off.

By default every test gets its own SQLite file. Set ICUMP_TEST_DATABASE_URL to run the whole
suite against PostgreSQL instead (CI does), e.g.
    ICUMP_TEST_DATABASE_URL=postgresql+psycopg://icump:pw@localhost:5432/icump
The database is emptied before each test, so point it at a disposable one.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from core.config import settings

PG_URL = os.environ.get("ICUMP_TEST_DATABASE_URL", "")


def _empty(url: str) -> None:
    from sqlalchemy import create_engine
    from services.store import md
    engine = create_engine(url)
    md.drop_all(engine)
    engine.dispose()


@pytest.fixture
def db_url(tmp_path):
    """``db_url(name)`` -> URL of a clean database; the same name gives the same database."""
    seen = {}

    def make(name: str = "t.db") -> str:
        if name not in seen:
            if PG_URL:
                _empty(PG_URL)
            seen[name] = PG_URL or f"sqlite:///{(tmp_path / name).as_posix()}"
        return seen[name]
    return make


@pytest.fixture
def client(tmp_path, monkeypatch, db_url):
    monkeypatch.setattr(settings, "DATABASE_URL", db_url())
    monkeypatch.setattr(settings, "DEMO_MODE", False)
    monkeypatch.setattr(settings, "AUTH_MODE", "dev")
    monkeypatch.setattr(settings, "ACM_OUTBOUND_DIR", str(tmp_path / "pcd04"))
    monkeypatch.setattr(settings, "SUBSCRIPTION_SECRET", "s3cret")
    import main
    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def service(client):
    return client.app.state.icump
