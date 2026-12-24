"""Tests against a real PostgreSQL server, where the live site keeps its data.

Skipped unless TEST_DATABASE_URL is set, as it is in CI.
"""

import os
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Lock
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine, select
from app.main import app
from app.models import db
from app.models.db import PendingSubscription, Subscriber, engine_url, utc_now
from app.services import alerts

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")

PLACE = {"location": "Nairobi", "place": "Nairobi, KE", "lat": -1.3, "lon": 36.8}


def subscriber(name: str, **overrides) -> Subscriber:
    fields = {"id": name, "email": f"{name}@example.com", "token": f"token-{name}", "confirmed": True}
    return Subscriber(**{**PLACE, **fields, **overrides})


@pytest.fixture
def engine():
    engine = create_engine(engine_url(DATABASE_URL))
    SQLModel.metadata.drop_all(engine)
    SQLModel.metadata.create_all(engine)
    yield engine
    SQLModel.metadata.drop_all(engine)
    engine.dispose()


def test_unused_details_are_deleted(engine):
    now = utc_now()
    old = now - timedelta(hours=alerts.CONFIRM_HOURS + 1)
    with Session(engine) as session:
        session.add(subscriber("keep"))
        session.add(subscriber("waiting", confirmed=False, confirm_requested_at=now))
        session.add(subscriber("left", active=False))
        session.add(subscriber("silent", confirmed=False, confirm_requested_at=old))
        session.add(PendingSubscription(token="old", email="a@example.com", created_at=old, **PLACE))
        session.add(PendingSubscription(token="new", email="b@example.com", **PLACE))
        session.commit()
    
    with patch("app.services.alerts.get_engine", return_value=engine):
        assert alerts.delete_unused_data() == 3
    
    with Session(engine) as session:
        assert {row.id for row in session.exec(select(Subscriber))} == {"keep", "waiting"}
        assert [row.token for row in session.exec(select(PendingSubscription))] == ["new"]


@pytest.mark.parametrize("tokens", [("first", "second"), ("first", "first")])
def test_links_for_one_address_confirmed_at_the_same_moment(engine, tokens):
    """One starts the alerts; the other is told its link is used, as when opened later, not a server error."""
    with Session(engine) as session:
        for token in sorted(set(tokens)):
            session.add(PendingSubscription(token=token, email="amina@example.com", **PLACE))
        session.commit()
    
    # Hold each back until both have found their request, before either has locked it
    together = Barrier(2, timeout=10)
    waited, failed = [], []
    
    def wait_before_locking(connection, cursor, statement, *args):
        if "FOR UPDATE" in statement:
            waited.append(True)
            together.wait()
    
    event.listen(engine, "before_cursor_execute", wait_before_locking)
    event.listen(engine, "handle_error", lambda context: failed.append(context.original_exception))
    client = TestClient(app, raise_server_exceptions=False)
    with patch("app.routers.subscribe.get_engine", return_value=engine), ThreadPoolExecutor(2) as threads:
        statuses = list(threads.map(lambda token: client.post(f"/api/confirm/{token}").status_code, tokens))
    
    assert len(waited) == 2
    assert sorted(statuses) == [200, 404]
    # The second waited rather than being turned away by the database
    assert failed == []
    with Session(engine) as session:
        assert len(session.exec(select(Subscriber)).all()) == 1
        assert session.exec(select(PendingSubscription)).all() == []


def test_a_failed_query_keeps_addresses_out_of_the_log(engine, monkeypatch):
    """PostgreSQL's error text quotes the row, which hiding the parameters doesn't cover."""
    monkeypatch.setattr("app.models.db.settings.database_url", DATABASE_URL)
    db.get_engine.cache_clear()
    try:
        for clash in ({"email": "amina@example.com"}, {"email": "amina@example.com", "place": None}):
            with pytest.raises(IntegrityError) as failure, Session(db.get_engine()) as session:
                session.add(subscriber("amina"))
                session.add(subscriber("other", **clash))
                session.commit()
            logged = "".join(traceback.format_exception(failure.value))
            assert "amina@example.com" not in logged
            assert "token-" not in logged
            assert "constraint" in logged
    finally:
        db.close_engine()


def test_unsubscribing_deletes_the_row(engine):
    with Session(engine) as session:
        session.add(subscriber("amina"))
        session.add(PendingSubscription(token="change", email="amina@example.com", **PLACE))
        session.commit()
    
    with patch("app.routers.subscribe.get_engine", return_value=engine):
        response = TestClient(app).post("/api/unsubscribe/token-amina")
    
    assert response.status_code == 200
    with Session(engine) as session:
        assert session.exec(select(Subscriber)).all() == []
        assert session.exec(select(PendingSubscription)).all() == []


@pytest.mark.parametrize("path", ["/api/confirm/abc%00def", "/api/unsubscribe/abc%00def"])
def test_a_nul_byte_in_a_token_is_a_404_not_a_database_error(engine, path):
    """SQLite shrugs at these; PostgreSQL raises, which is why this runs here."""
    with patch("app.routers.subscribe.get_engine", return_value=engine):
        assert TestClient(app).post(path).status_code == 404


def test_columns_added_since_launch_are_added_to_an_older_table(engine):
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE alert_subscriber DROP COLUMN confirmed"))
    
    with patch("app.models.db.get_engine", return_value=engine):
        db.create_tables()
    
    with Session(engine) as session:
        session.add(subscriber("amina"))
        session.commit()
        assert session.exec(select(Subscriber)).one().confirmed is True


def test_a_burst_of_requests_waits_for_the_few_connections_kept(monkeypatch):
    """More calls at once than the pool allows queue for a connection rather than fail."""
    monkeypatch.setattr("app.models.db.settings.database_url", DATABASE_URL)
    db.get_engine.cache_clear()
    engine = db.get_engine()
    in_use, lock = [], Lock()
    
    def query(_):
        with engine.connect() as connection:
            with lock:
                in_use.append(engine.pool.checkedout())
            return connection.execute(text("SELECT pg_sleep(0.1), 1")).one()[1]
    
    try:
        with ThreadPoolExecutor(15) as threads:
            results = list(threads.map(query, range(15)))
    finally:
        engine.dispose()
        db.get_engine.cache_clear()
    
    assert results == [1] * 15
    assert max(in_use) == db.DB_POOL_SIZE + db.DB_MAX_OVERFLOW
