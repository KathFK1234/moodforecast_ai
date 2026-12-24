"""Integration tests for API endpoints with mocked weather client."""

import asyncio
from functools import partial
import json
import logging
import re
import pytest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select
from app.config import settings
from app.main import (
    FORGET_INTERVAL_SECONDS, HideTokens, api_limiter, app, forget_old_addresses, form_limiter, place_limiter,
    warn_if_email_links_are_local, warn_if_subscribers_would_be_lost
)
from app.models.db import PendingSubscription, Subscriber
from app.routers import docs
from app.services.activity_advisor import _pitch, find_activity
from app.services.locality import build_place
from app.models.schemas import normalise_email
from app.services import alerts, mailer
from app.services.cache import cache
from app.services.weather import STALE_SECONDS


client = TestClient(app)


_engines_to_dispose = []


def memory_engine():
    """A fresh in-memory database with the tables created, closed after the test."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    _engines_to_dispose.append(engine)
    return engine


@pytest.fixture(autouse=True)
def dispose_memory_engines():
    """Close each test's databases itself rather than leave their connections to the garbage collector."""
    yield
    while _engines_to_dispose:
        _engines_to_dispose.pop().dispose()


# The mocked places are judged at midday there, not at whatever time the tests run:
# in the small hours only quiet activities are offered
MIDDAY_IN_NAIROBI = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def mock_weather():
    """Mock weather client for all tests."""
    with patch('app.routers.forecast.get_weather_client') as mock_forecast, \
         patch('app.routers.common.build_place', partial(build_place, now_utc=MIDDAY_IN_NAIROBI)), \
         patch('app.routers.wellbeing.get_weather_client') as mock_wellbeing, \
         patch('app.routers.activity.get_weather_client') as mock_activity, \
         patch('app.routers.subscribe.get_weather_client') as mock_subscribe, \
         patch('app.routers.subscribe.get_engine', return_value=memory_engine()):
        
        mock_client = AsyncMock()
        
        # Mock location lookup
        mock_client.get_location_by_name = AsyncMock(return_value={
            "lat": -1.2921,
            "lon": 36.8219,
            "name": "Nairobi",
            "timezone": "Africa/Nairobi",
            "country": "KE"
        })
        
        # Mock weather in the weather client's normalised format
        current = {
            "temperature": 18,
            "feels_like": 16.5,
            "humidity": 74,
            "wind_speed": 12,
            "is_day": True,
            "condition_code": 2,
            "condition": "Partly Cloudy"
        }
        mock_client.get_current = AsyncMock(return_value=current)
        mock_client.get_forecast = AsyncMock(return_value={
            "current": current,
            "daily": [
                {
                    "date": "2026-10-05", "condition": "Clear", "temp_max": 26.0, "temp_min": 16.0,
                    "humidity": 60, "precipitation_chance": 5, "uv_index": 9.8,
                    "sunrise": "06:17", "sunset": "18:24"
                },
                {
                    "date": "2026-10-06", "condition": "Thunderstorm", "temp_max": 12.0, "temp_min": 6.0,
                    "humidity": 90, "precipitation_chance": 100, "uv_index": 2.0,
                    "sunrise": "06:17", "sunset": "18:24"
                },
            ],
            "utc_offset_seconds": 10800,
            "elevation": 1668.0
        })
        mock_client.get_sea = AsyncMock(return_value={"coastal": False, "sea_temp_c": None})
        
        mock_forecast.return_value = mock_client
        mock_wellbeing.return_value = mock_client
        mock_activity.return_value = mock_client
        mock_subscribe.return_value = mock_client
        
        yield mock_client


def test_health_check():
    """GET /health should return ok status."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_check_answers_head_requests():
    """Uptime monitors often send HEAD; a 404 would look like the site is down."""
    assert client.head("/health").status_code == 200


def test_api_schema_operation_ids_are_unique():
    """Client generators refuse a schema that uses one operation ID twice."""
    operations = [
        operation["operationId"]
        for path in client.get("/openapi.json").json()["paths"].values()
        for operation in path.values()
    ]
    assert len(operations) == len(set(operations))


def confirm_token(outbox):
    """The token in the last confirmation link emailed."""
    text = outbox[-1][1].get_body(("plain",)).get_content()
    return re.search(r"\?confirm=([\w-]+)", text).group(1)


def subscribe_and_confirm(outbox, **request):
    """Ask for alerts, then follow the emailed link, as a subscriber would."""
    alerts._recently_sent.clear()  # Each request in a test gets its own email
    response = client.post("/api/subscribe", json=request)
    assert response.status_code == 202
    return client.post(f"/api/confirm/{confirm_token(outbox)}")


def test_subscribe_asks_for_confirmation_first(mock_weather, outbox):
    """Nothing is subscribed until the emailed link is followed."""
    engine = memory_engine()
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        response = client.post("/api/subscribe", json={
            "email": "amina@example.com", "location": "Nairobi", "activity": "running"
        })
    assert response.status_code == 202
    assert response.json() == {
        "email": "amina@example.com", "location": "Nairobi, KE", "activity": "running",
        "status": "pending", "confirmation_sent": True,
    }
    with Session(engine) as session:
        assert session.exec(select(Subscriber)).all() == []
        assert len(session.exec(select(PendingSubscription)).all()) == 1
    
    assert len(outbox) == 1
    message = outbox[0][1]
    assert message["To"] == "amina@example.com"
    assert message["Subject"] == "Confirm your MoodForecast alerts for Nairobi, KE"
    link = f"https://moodforecast.test/?confirm={confirm_token(outbox)}"
    text = message.get_body(("plain",)).get_content()
    assert link in text
    assert link in message.get_body(("html",)).get_content()
    assert "how the weather suits running" in text
    assert "48 hours" in text
    # Not subscribed yet, so nothing to unsubscribe from
    assert "unsubscribe" not in text.lower()
    assert message["List-Unsubscribe"] is None


def test_subscribe_never_reveals_a_subscribers_token(mock_weather, outbox):
    """Typing someone's address in must not hand over their unsubscribe link."""
    subscribe_and_confirm(outbox, email="amina@example.com", location="Nairobi")
    response = client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
    assert set(response.json()) == {"email", "location", "activity", "status", "confirmation_sent"}


def test_confirming_starts_the_alerts(mock_weather, outbox):
    engine = memory_engine()
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        response = subscribe_and_confirm(outbox, email="amina@example.com", location="nairobi", language="sw")
    assert response.status_code == 200
    assert response.json() == {
        "email": "amina@example.com", "location": "Nairobi, KE", "activity": None, "status": "subscribed"
    }
    
    with Session(engine) as session:
        subscriber = session.exec(select(Subscriber)).one()
        assert session.exec(select(PendingSubscription)).all() == []
    assert subscriber.email == "amina@example.com"
    assert subscriber.location == "nairobi"
    assert subscriber.place == "Nairobi, KE"
    assert (subscriber.lat, subscriber.lon) == (-1.2921, 36.8219)
    assert subscriber.utc_offset_seconds == 10800
    assert subscriber.activity is None
    assert subscriber.language == "sw"
    assert subscriber.active is True
    assert subscriber.confirmed is True
    assert subscriber.token
    
    # Then the welcome email, with the unsubscribe link
    message = outbox[-1][1]
    assert message["Subject"] == "You're subscribed to MoodForecast for Nairobi, KE"
    link = f"https://moodforecast.test/?unsubscribe={subscriber.token}"
    text = message.get_body(("plain",)).get_content()
    assert "a new activity to try" in text
    assert "around 07:00" in text
    assert link in text
    assert link in message.get_body(("html",)).get_content()
    assert message["List-Unsubscribe"] == f"<https://moodforecast.test/api/unsubscribe/{subscriber.token}>"
    assert message["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_confirmation_through_brevo(mock_weather, brevo):
    """The whole flow works when email goes through Brevo's API instead of SMTP."""
    sent, _ = brevo
    assert client.get("/api/alerts").json() == {"available": True}
    response = client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
    assert response.json()["confirmation_sent"] is True
    request = json.loads(sent[-1].content)
    assert request["to"] == [{"email": "amina@example.com"}]
    assert request["subject"] == "Confirm your MoodForecast alerts for Nairobi, KE"
    token = re.search(r"\?confirm=([\w-]+)", request["textContent"]).group(1)
    
    assert client.post(f"/api/confirm/{token}").status_code == 200
    welcome = json.loads(sent[-1].content)
    assert welcome["subject"] == "You're subscribed to MoodForecast for Nairobi, KE"
    assert welcome["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_a_confirmation_link_works_once(mock_weather, outbox):
    client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
    token = confirm_token(outbox)
    assert client.post(f"/api/confirm/{token}").status_code == 200
    again = client.post(f"/api/confirm/{token}")
    assert again.status_code == 404
    assert "expired or has already been used" in again.json()["detail"]


def test_a_link_confirmed_first_by_another_request_is_used_on_sqlite_too(mock_weather, tmp_path):
    """SQLite has no row locks to wait on (test_postgres.py has those), so the clash itself is handled."""
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    SQLModel.metadata.create_all(engine)
    place = {"location": "Nairobi", "place": "Nairobi, KE", "lat": -1.3, "lon": 36.8}
    with Session(engine) as session:
        session.add(PendingSubscription(token="link", email="amina@example.com", **place))
        session.commit()
    first = []
    
    def confirmed_elsewhere(session, *args):
        if first:
            return
        first.append(True)
        with Session(engine) as other:
            other.add(Subscriber(id="first", token="first", email="amina@example.com", confirmed=True, **place))
            other.delete(other.get(PendingSubscription, "link"))
            other.commit()
    
    event.listen(Session, "before_flush", confirmed_elsewhere)
    try:
        with patch('app.routers.subscribe.get_engine', return_value=engine):
            response = client.post("/api/confirm/link")
    finally:
        event.remove(Session, "before_flush", confirmed_elsewhere)
    
    assert response.status_code == 404
    assert "already been used" in response.json()["detail"]
    with Session(engine) as session:
        assert [row.id for row in session.exec(select(Subscriber))] == ["first"]
    engine.dispose()


def test_a_confirmation_link_expires(mock_weather, outbox):
    engine = memory_engine()
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
        with Session(engine) as session:
            pending = session.exec(select(PendingSubscription)).one()
            pending.created_at -= timedelta(hours=49)
            session.add(pending)
            session.commit()
        assert client.post(f"/api/confirm/{confirm_token(outbox)}").status_code == 404


def test_an_earlier_subscriber_confirms_from_the_emailed_link(mock_weather, outbox):
    """A subscriber from before confirmation keeps their subscription and token once they confirm."""
    engine = memory_engine()
    with Session(engine) as session:
        session.add(Subscriber(
            id="old-1", email="amina@example.com", token="old-token", location="nairobi",
            place="Nairobi, KE", lat=-1.2921, lon=36.8219, activity="running", confirmed=False,
        ))
        session.commit()
    with patch('app.services.alerts.get_engine', return_value=engine), \
         patch('app.routers.subscribe.get_engine', return_value=engine):
        asyncio.run(alerts.request_confirmations())
        response = client.post(f"/api/confirm/{confirm_token(outbox)}")
    assert response.status_code == 200
    assert response.json()["activity"] == "running"
    with Session(engine) as session:
        subscriber = session.exec(select(Subscriber)).one()
    assert subscriber.confirmed is True
    assert subscriber.token == "old-token"


def test_unknown_confirmation_token(mock_weather):
    assert client.post("/api/confirm/not-a-real-token").status_code == 404


def test_changes_need_confirming_too(mock_weather, outbox):
    """Nobody can change someone else's alerts by typing their address in."""
    engine = memory_engine()
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        subscribe_and_confirm(outbox, email="amina@example.com", location="Nairobi")
        with Session(engine) as session:
            token = session.exec(select(Subscriber)).one().token
        
        alerts._recently_sent.clear()
        client.post("/api/subscribe", json={
            "email": " Amina@Example.com ", "location": "Nairobi", "activity": "a picnic"
        })
        with Session(engine) as session:
            assert session.exec(select(Subscriber)).one().activity is None
        
        response = client.post(f"/api/confirm/{confirm_token(outbox)}")
    assert response.json()["status"] == "updated"
    assert response.json()["activity"] == "a picnic"
    with Session(engine) as session:
        subscriber = session.exec(select(Subscriber)).one()
    assert subscriber.activity == "a picnic"
    assert subscriber.token == token


@pytest.mark.parametrize("email", ["invalid", "amina@", "@example.com", "amina@example", "a b@example.com", ""])
def test_subscribe_rejects_malformed_email(mock_weather, email):
    """Emails need a name, an @ and a domain with a dot."""
    response = client.post("/api/subscribe", json={"email": email, "location": "Nairobi"})
    assert response.status_code == 422


def test_subscribe_understands_activities_in_free_text(mock_weather, outbox):
    """The activity is stored under the advisor's name for it."""
    response = client.post("/api/subscribe", json={
        "email": "amina@example.com", "location": "Nairobi", "activity": "Go for a run"
    })
    assert response.status_code == 202
    assert response.json()["activity"] == "running"


def test_subscribe_rejects_unknown_activity(mock_weather):
    response = client.post("/api/subscribe", json={
        "email": "amina@example.com", "location": "Nairobi", "activity": "underwater basket weaving"
    })
    assert response.status_code == 422


def test_subscribe_rejects_blank_location(mock_weather):
    """Location is required, not just present."""
    response = client.post("/api/subscribe", json={"email": "amina@example.com", "location": "   "})
    assert response.status_code == 422


def test_subscribe_rejects_unknown_location(mock_weather, outbox):
    """An alert can't be sent for a place the geocoder can't find."""
    mock_weather.get_location_by_name.return_value = {
        "error": "Location 'UnknownPlace123' not found",
        "lat": None,
        "lon": None
    }
    response = client.post("/api/subscribe", json={"email": "amina@example.com", "location": "UnknownPlace123"})
    assert response.status_code == 422
    assert "not found" in response.json()["detail"]
    assert outbox == []


def test_unsubscribe_deletes_the_subscriber(mock_weather, outbox):
    """POST /api/unsubscribe/{token} should delete their details; subscribing again starts afresh."""
    engine = memory_engine()
    
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        subscribe_and_confirm(outbox, email="amina@example.com", location="Nairobi")
        alerts._recently_sent.clear()
        assert client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"}).status_code == 202
        with Session(engine) as session:
            token = session.exec(select(Subscriber)).one().token
        
        response = client.post(f"/api/unsubscribe/{token}")
        assert response.status_code == 200
        assert response.json() == {"email": "amina@example.com", "status": "unsubscribed"}
        with Session(engine) as session:
            assert session.exec(select(Subscriber)).all() == []
            assert session.exec(select(PendingSubscription)).all() == []
        
        # Using the link twice says so
        repeat = client.post(f"/api/unsubscribe/{token}")
        assert repeat.status_code == 404
        assert "already unsubscribed" in repeat.json()["detail"]
        
        alerts._recently_sent.clear()
        again = subscribe_and_confirm(outbox, email="amina@example.com", location="Nairobi")
        assert again.json()["status"] == "subscribed"
        with Session(engine) as session:
            subscriber = session.exec(select(Subscriber)).one()
            assert subscriber.active is True
            assert subscriber.token != token


@pytest.mark.parametrize("path", ["/api/confirm/abc%00def", "/api/unsubscribe/abc%00def"])
def test_a_token_with_a_nul_byte_is_just_an_unknown_token(path):
    """PostgreSQL raises on these rather than finding nothing."""
    assert client.post(path).status_code == 404


def test_opening_the_mail_header_link_in_a_browser_asks_on_the_page(mock_weather, outbox):
    engine = memory_engine()
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        subscribe_and_confirm(outbox, email="amina@example.com", location="Nairobi")
        with Session(engine) as session:
            token = session.exec(select(Subscriber)).one().token
        response = client.get(f"/api/unsubscribe/{token}", follow_redirects=False)
        with Session(engine) as session:
            assert session.exec(select(Subscriber)).one().token == token  # Still subscribed
    assert response.status_code == 303
    assert response.headers["location"] == f"/?unsubscribe={token}"


def test_nul_bytes_are_refused_before_they_reach_the_database():
    email = client.post("/api/unsubscribe-link", json={"email": "a\x00b@example.com"})
    location = client.post("/api/subscribe", json={"email": "a@example.com", "location": "Nai\x00robi"})
    assert email.status_code == 422
    assert location.status_code == 422


def test_unsubscribe_unknown_token(mock_weather):
    response = client.post("/api/unsubscribe/not-a-real-token")
    assert response.status_code == 404


def test_first_daily_alert_waits_for_the_next_morning(mock_weather, outbox):
    """Confirming after the alert hour should not trigger an alert the same day."""
    engine = memory_engine()
    # The mocked location is UTC+3: 12:00 UTC is 15:00 there, 02:00 UTC is 05:00
    afternoon = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
    before_dawn = datetime(2026, 10, 5, 2, 0, tzinfo=timezone.utc)
    
    with patch('app.routers.subscribe.get_engine', return_value=engine), \
         patch('app.routers.subscribe.datetime') as clock:
        clock.now.return_value = afternoon
        subscribe_and_confirm(outbox, email="amina@example.com", location="Nairobi")
        clock.now.return_value = before_dawn
        subscribe_and_confirm(outbox, email="ben@example.com", location="Nairobi")
    
    with Session(engine) as session:
        by_email = {s.email: s for s in session.exec(select(Subscriber)).all()}
    assert by_email["amina@example.com"].last_sent_on == "2026-10-05"
    # Confirmed before the alert hour, so today's alert is still to come
    assert by_email["ben@example.com"].last_sent_on is None


def test_alerts_status_says_whether_email_is_configured(outbox):
    assert client.get("/api/alerts").json() == {"available": True}


def test_alerts_status_without_email():
    assert client.get("/api/alerts").json() == {"available": False}


def test_subscribe_needs_email_configured(mock_weather):
    """Without email the request could never be confirmed, so say so instead of storing it."""
    engine = memory_engine()
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        response = client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
    assert response.status_code == 503
    assert response.json()["detail"] == "Email alerts aren't available right now. Please try again later."
    with Session(engine) as session:
        assert session.exec(select(PendingSubscription)).all() == []


def test_subscribe_survives_a_mail_failure(mock_weather, outbox, monkeypatch):
    def unreachable(host, port, **kwargs):
        raise ConnectionRefusedError("nothing listening")
    
    monkeypatch.setattr(mailer.smtplib, "SMTP", unreachable)
    engine = memory_engine()
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        response = client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
    assert response.status_code == 202
    assert response.json()["confirmation_sent"] is False
    # Nobody holds a link to it, so the details aren't kept
    with Session(engine) as session:
        assert session.exec(select(PendingSubscription)).all() == []


def test_unsubscribe_link_is_emailed_to_subscribers_only(mock_weather, outbox):
    engine = memory_engine()
    
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        subscribe_and_confirm(outbox, email="amina@example.com", location="Nairobi")
        # Asked for, but never confirmed
        client.post("/api/subscribe", json={"email": "ben@example.com", "location": "Nairobi"})
        with Session(engine) as session:
            token = session.exec(select(Subscriber)).one().token
        outbox.clear()
        
        subscribed = client.post("/api/unsubscribe-link", json={"email": "Amina@example.com"})
        stranger = client.post("/api/unsubscribe-link", json={"email": "nobody@example.com"})
        pending = client.post("/api/unsubscribe-link", json={"email": "ben@example.com"})
    
    # Same answer for all, so the endpoint doesn't reveal who is subscribed
    assert subscribed.status_code == stranger.status_code == pending.status_code == 202
    assert subscribed.json() == stranger.json() == pending.json() == {"status": "sent_if_subscribed"}
    
    assert len(outbox) == 1
    message = outbox[0][1]
    assert message["To"] == "amina@example.com"
    assert f"https://moodforecast.test/?unsubscribe={token}" in message.get_body(("plain",)).get_content()


def test_repeat_requests_do_not_flood_an_inbox(mock_weather, outbox):
    """Typing someone's address into the forms again and again sends each email once."""
    statuses = []
    for _ in range(5):
        response = client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
        assert response.status_code == 202
        assert response.json()["confirmation_sent"] is True
        statuses.append(response.json()["status"])
    assert statuses == ["pending"] + ["already_sent"] * 4
    assert [message["Subject"] for _, message in outbox] == ["Confirm your MoodForecast alerts for Nairobi, KE"]
    
    client.post(f"/api/confirm/{confirm_token(outbox)}")
    outbox.clear()
    for _ in range(5):
        assert client.post("/api/unsubscribe-link", json={"email": "amina@example.com"}).status_code == 202
    assert [message["Subject"] for _, message in outbox] == ["Your MoodForecast unsubscribe link"]
    
    # A different address is not held back
    client.post("/api/subscribe", json={"email": "ben@example.com", "location": "Nairobi"})
    assert outbox[-1][1]["To"] == "ben@example.com"


def test_a_quick_second_request_does_not_replace_the_emailed_one(mock_weather, outbox):
    """The link already sent applies the details it was sent for; a change has to wait for a new link."""
    engine = memory_engine()
    with patch('app.routers.subscribe.get_engine', return_value=engine):
        client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
        second = client.post("/api/subscribe", json={
            "email": "amina@example.com", "location": "Nairobi", "activity": "a picnic"
        })
        assert second.json()["status"] == "already_sent"
        with Session(engine) as session:
            assert [p.activity for p in session.exec(select(PendingSubscription))] == [None]
        assert client.post(f"/api/confirm/{confirm_token(outbox)}").json()["activity"] is None


def test_a_burst_of_searches_does_not_lift_the_inbox_guard(mock_weather, outbox):
    """Filling the shared cache must not let the same email be sent again early."""
    client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
    for n in range(cache.max_entries + 10):
        cache.set(f"suggest:place {n}", [])
    client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi"})
    assert len(outbox) == 1


def test_unsubscribe_link_needs_email_configured(mock_weather):
    response = client.post("/api/unsubscribe-link", json={"email": "amina@example.com"})
    assert response.status_code == 503


def test_subscribe_endpoint_missing_email(mock_weather):
    """POST /api/subscribe without email should return 422."""
    response = client.post("/api/subscribe", json={
        "location": "Nairobi"
    })
    assert response.status_code == 422


def test_activities_endpoint():
    """GET /api/activities should list the activities a subscriber can choose."""
    response = client.get("/api/activities")
    assert response.status_code == 200
    assert "running" in response.json()
    assert "stargazing" in response.json()


def test_forecast_endpoint(mock_weather):
    """GET /api/forecast should return current weather for the location."""
    response = client.get("/api/forecast/Nairobi")
    assert response.status_code == 200
    data = response.json()
    assert data["location"] == "Nairobi, KE"
    assert (data["lat"], data["lon"]) == (-1.2921, 36.8219)
    assert data["weather"] == {
        "temp_c": 18,
        "feels_like_c": 16.5,
        "condition": "Partly Cloudy",
        "humidity": 74,
        "wind_kph": 12,
        "is_day": True
    }
    assert data["forecast_days"] == 2
    assert data["daily"][0] == {
        "date": "2026-10-05",
        "condition": "Clear",
        "temp_max_c": 26.0,
        "temp_min_c": 16.0,
        "precipitation_chance": 5,
        "uv_index": 9.8,
        "sunrise": "06:17",
        "sunset": "18:24",
        # 65 baseline + 15 clear + 10 comfortable (21°C average)
        "mood_score": 90,
        "mood_label": "Radiant"
    }
    # 65 baseline - 20 storm - 15 cold (9°C average) - 8 humid
    assert data["daily"][1]["mood_score"] == 22
    assert data["daily"][1]["mood_label"] == "Heavy"


def test_wellbeing_endpoint(mock_weather):
    """GET /api/wellbeing should return weather plus mood scoring."""
    response = client.get("/api/wellbeing/Nairobi")
    assert response.status_code == 200
    data = response.json()
    assert data["location"] == "Nairobi, KE"
    assert data["weather"]["condition"] == "Partly Cloudy"
    # 65 baseline - 5 cloud cover + 10 comfortable temperature
    assert data["mood_score"] == 70
    assert data["mood_label"] == "Steady"
    assert data["baseline_score"] == 65
    assert data["factors"] == [
        {"label": "Cloud cover", "delta": -5},
        {"label": "Comfortable temperature", "delta": 10}
    ]
    assert data["ai_summary"] == (
        "Partly cloudy and 18°C in Nairobi, KE. Comfortable temperature helps, "
        "while cloud cover pulls the score down."
    )
    assert data["energy_level"] in ["High", "Medium", "Low", "Very Low"]
    assert data["risk_level"] in ["Minimal", "Low", "Moderate", "High"]
    assert len(data["recommendations"]) > 0
    assert len(data["curiosity"]) == 3
    for prompt in data["curiosity"]:
        assert prompt["location"] in prompt["question"]
        assert prompt["location"] != "Nairobi"


def test_activity_endpoint(mock_weather):
    """GET /api/activity should judge an activity against the current weather."""
    response = client.get("/api/activity/Nairobi", params={"activity": "Can I go for a run?"})
    assert response.status_code == 200
    data = response.json()
    assert data["location"] == "Nairobi, KE"
    assert data["weather"]["condition"] == "Partly Cloudy"
    assert data["activity"] == "running"
    assert data["recognised"] is True
    # Partly cloudy, 18°C, 12 km/h wind, daytime: nothing in the way
    assert data["verdict"] == "go"
    assert data["reasons"] == ["Partly cloudy and 18°C with 12 km/h of wind — hard to ask for more."]
    assert data["suggestion"] is None
    assert len(data["curiosity"]["places"]) == 3


def test_activity_endpoint_says_no_when_the_weather_rules_it_out(mock_weather):
    """18°C is too cold for skiing and there is no snow."""
    response = client.get("/api/activity/Nairobi", params={"activity": "skiing"})
    assert response.status_code == 200
    data = response.json()
    assert data["activity"] == "snow sports"
    assert data["verdict"] == "skip"
    assert data["suggestion"]


def test_activity_endpoint_requires_an_activity(mock_weather):
    assert client.get("/api/activity/Nairobi").status_code == 422
    assert client.get("/api/activity/Nairobi", params={"activity": ""}).status_code == 422


def test_random_activity_endpoint(mock_weather):
    """GET /api/random-activity should pick something the weather suits."""
    response = client.get("/api/random-activity/Nairobi")
    assert response.status_code == 200
    data = response.json()
    assert data["location"] == "Nairobi, KE"
    assert data["verdict"] == "go"
    assert data["activity"] in data["headline"]
    # The weather's reason, any caveat the activity carries (ice skating's safety note), then its pitch
    assert len(data["reasons"]) >= 2
    assert data["reasons"][-1] == _pitch(find_activity(data["activity"]), build_place("Nairobi, KE", -1.2921))
    
    again = client.get("/api/random-activity/Nairobi", params={"exclude": data["activity"]})
    assert again.json()["activity"] != data["activity"]


def test_activity_endpoint_rules_out_what_the_place_cannot_offer(mock_weather):
    """The mocked Nairobi is inland, so the sea is out whatever the weather."""
    response = client.get("/api/activity/Nairobi", params={"activity": "Go surfing"})
    data = response.json()
    assert data["verdict"] == "skip"
    assert data["reasons"] == ["Nairobi isn't on the coast, so surfing would mean a trip to the sea first."]
    assert data["suggestion"].startswith("Something that does work in Nairobi right now: ")


def test_random_activity_fits_the_place(mock_weather):
    not_in_nairobi = {"a beach day", "surfing", "snorkelling", "sailing", "snow sports", "cricket", "baseball", "golf"}
    for _ in range(40):
        assert client.get("/api/random-activity/Nairobi").json()["activity"] not in not_in_nairobi


def test_local_activities_endpoint(mock_weather):
    """GET /api/activities/{location} should list what is practical there."""
    response = client.get("/api/activities/Nairobi")
    assert response.status_code == 200
    choices = response.json()
    assert choices[0] == {
        "name": "running", "prompt": "Go for a run", "group": "Sport and exercise", "favourite": True,
        "family": "runs, walks and workouts", "suited": True,
    }
    # Kenya's favourites come first and are flagged; the rest are not
    favourites = [choice["name"] for choice in choices if choice["favourite"]]
    assert favourites == [choice["name"] for choice in choices[:len(favourites)]]
    assert "a safari" in favourites
    assert {choice["group"] for choice in choices} == {
        "Sport and exercise", "Out and about", "On the water", "Indoors"
    }
    names = [choice["name"] for choice in choices]
    assert "surfing" not in names
    assert "snow sports" not in names
    
    mock_weather.get_sea.return_value = {"coastal": True, "sea_temp_c": 27.6}
    names = [choice["name"] for choice in client.get("/api/activities/Mombasa").json()]
    assert "a beach day" in names


def test_local_activities_say_which_suit_the_weather_now(mock_weather):
    """`suited` marks the pool a random pick comes from: in a thunderstorm, indoor activities only."""
    choices = client.get("/api/activities/Nairobi").json()
    assert {c["name"] for c in choices if c["suited"]} > {"running", "cycling", "reading"}
    stormy = dict(mock_weather.get_forecast.return_value["current"], condition="Thunderstorm")
    mock_weather.get_forecast.return_value = dict(mock_weather.get_forecast.return_value, current=stormy)
    choices = client.get("/api/activities/Nairobi").json()
    suited = {c["name"] for c in choices if c["suited"]}
    assert suited and all(c["group"] == "Indoors" for c in choices if c["suited"])
    # Still listed, so the subscription form can offer them for other days
    assert "running" in {c["name"] for c in choices}


def test_random_activity_takes_a_choice_only_when_the_rules_allow_it(mock_weather):
    picked = client.get("/api/random-activity/Nairobi", params={"choose": "cycling"}).json()
    assert picked["activity"] == "cycling"
    assert picked["verdict"] == "go"
    # Surfing inland is never picked, whatever the page asks for
    for _ in range(20):
        assert client.get("/api/random-activity/Nairobi", params={"choose": "surfing"}).json()["activity"] != "surfing"
    stormy = dict(mock_weather.get_forecast.return_value["current"], condition="Thunderstorm")
    mock_weather.get_forecast.return_value = dict(mock_weather.get_forecast.return_value, current=stormy)
    for _ in range(20):
        data = client.get("/api/random-activity/Nairobi", params={"choose": "cycling"}).json()
        assert data["activity"] != "cycling"
        assert data["verdict"] == "go"
    assert client.get("/api/random-activity/Nairobi", params={"choose": "x" * 41}).status_code == 422


def test_local_checks_survive_a_failed_sea_lookup(mock_weather):
    """Without the sea lookup, asking is given the benefit of the doubt and picks stay cautious."""
    mock_weather.get_sea.return_value = None
    asked = client.get("/api/activity/Nairobi", params={"activity": "beach"}).json()
    # 18°C is brisk for the beach, but nothing claims Nairobi is inland
    assert asked["verdict"] == "maybe"
    assert not any("coast" in reason for reason in asked["reasons"])
    names = [choice["name"] for choice in client.get("/api/activities/Nairobi").json()]
    assert "a beach day" not in names


def test_subscribe_rejects_an_activity_the_place_cannot_offer(mock_weather, outbox):
    response = client.post("/api/subscribe", json={
        "email": "amina@example.com", "location": "Nairobi", "activity": "surfing"
    })
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Nairobi isn't on the coast, so surfing would mean a trip to the sea first. Pick another activity."
    )
    # Uncommon is allowed - it's still possible
    response = client.post("/api/subscribe", json={
        "email": "amina@example.com", "location": "Nairobi", "activity": "cricket"
    })
    assert response.status_code == 202


def test_locations_endpoint():
    """GET /api/locations should return suggestions for what has been typed."""
    suggestion = {
        "name": "Kisumu", "region": "Kisumu County", "country": "Kenya",
        "label": "Kisumu, Kisumu County, Kenya",
    }
    with patch('app.routers.locations.suggest_locations', AsyncMock(return_value=[suggestion])) as suggest:
        response = client.get("/api/locations", params={"q": "kis"})
    assert response.status_code == 200
    assert response.json() == [suggestion]
    suggest.assert_awaited_once_with("kis")
    assert client.get("/api/locations").status_code == 422


def test_forecast_unknown_location(mock_weather):
    """GET /api/forecast with unknown location should return 422."""
    mock_weather.get_location_by_name.return_value = {
        "error": "Location 'UnknownPlace123' not found",
        "lat": None,
        "lon": None
    }
    response = client.get("/api/forecast/UnknownPlace123")
    assert response.status_code == 422
    assert "not found" in response.json()["detail"]


def test_wellbeing_unknown_location(mock_weather):
    """GET /api/wellbeing with unknown location should return 422."""
    mock_weather.get_location_by_name.return_value = {
        "error": "Location 'UnknownPlace123' not found",
        "lat": None,
        "lon": None
    }
    response = client.get("/api/wellbeing/UnknownPlace123")
    assert response.status_code == 422
    assert "not found" in response.json()["detail"]


def test_forecast_weather_service_down(mock_weather):
    """GET /api/forecast should return 503 when the weather API fails."""
    mock_weather.get_forecast.side_effect = RuntimeError("Server error")
    response = client.get("/api/forecast/Nairobi")
    assert response.status_code == 503
    assert response.json()["detail"] == (
        "The weather service can't be reached right now. Please try again in a moment."
    )


def test_unexpected_errors_do_not_leak_details(mock_weather):
    mock_weather.get_forecast.side_effect = KeyError("secret_internal_name")
    response = client.get("/api/forecast/Nairobi")
    assert response.status_code == 500
    assert response.json()["detail"] == "Something went wrong on our side. Please try again."
    assert "secret_internal_name" not in response.text


def test_slow_weather_service_says_to_try_again(mock_weather):
    mock_weather.get_forecast.side_effect = TimeoutError("slow")
    mock_weather.get_current.side_effect = TimeoutError("slow")
    for path in ["/api/wellbeing/Nairobi", "/api/random-activity/Nairobi"]:
        response = client.get(path)
        assert response.status_code == 504
        assert response.json()["detail"] == (
            "The weather service is taking too long to answer. Please try again in a moment."
        )


def test_docs_available():
    """OpenAPI docs should be available at /docs."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    assert "openapi" in response.json()


def test_frontend_served():
    """GET / should serve the frontend and the assets it links to."""
    response = client.get("/")
    assert response.status_code == 200
    assert "MoodForecast AI" in response.text
    for asset in ["app.js", "styles.css", "favicon.ico"]:
        assert f'"{asset}' in response.text
        assert client.get(f"/{asset}").status_code == 200


def test_frontend_is_revalidated_not_blindly_cached():
    """A cached app.js must never be paired with a newer index.html."""
    for path in ["/", "/app.js", "/styles.css"]:
        response = client.get(path)
        assert response.headers["cache-control"] == "no-cache"
        
        # An unchanged file is still cheap: the browser gets a 304, with the same instruction
        unchanged = client.get(path, headers={"If-None-Match": response.headers["etag"]})
        assert unchanged.status_code == 304
        assert unchanged.headers["cache-control"] == "no-cache"


def test_cors_lets_other_sites_read_but_not_write():
    """Other sites can read the public GET endpoints, without credentials, and can't POST."""
    response = client.get("/health", headers={"Origin": "https://other.example"})
    assert response.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in response.headers
    
    preflight = client.options("/api/subscribe", headers={
        "Origin": "https://other.example",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    # A failed preflight stops the browser sending the POST
    assert preflight.status_code == 400
    assert "POST" not in preflight.headers["access-control-allow-methods"]


@pytest.mark.parametrize("path", [
    "/api/forecast/{}", "/api/wellbeing/{}", "/api/activities/{}",
    "/api/random-activity/{}", "/api/activity/{}?activity=run",
])
def test_overlong_locations_are_refused(mock_weather, path):
    assert client.get(path.format("x" * 121)).status_code == 422
    assert client.get(path.format("Nairobi")).status_code == 200


def test_subscribe_refuses_an_overlong_location_or_unknown_language(mock_weather):
    long = client.post("/api/subscribe", json={"email": "amina@example.com", "location": "x" * 121})
    assert long.status_code == 422
    odd = client.post("/api/subscribe", json={"email": "amina@example.com", "location": "Nairobi", "language": "xx"})
    assert odd.status_code == 422


class TestSecurityHeaders:
    """Test the headers that protect the page and the tokens in email links."""
    
    @pytest.mark.parametrize("path", ["/", "/health", "/api/alerts"])
    def test_every_response_has_them(self, path):
        response = client.get(path)
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["strict-transport-security"] == "max-age=31536000"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        # Only OpenStreetMap's map tiles come from elsewhere; scripts and styles never do
        policy = response.headers["content-security-policy"]
        assert "img-src 'self' data: https://tile.openstreetmap.org;" in policy
        assert "default-src 'self';" in policy and "script-src" not in policy and "style-src" not in policy
        # The page's "Use my location" may ask for the position; nothing embedded can
        assert "geolocation=(self)" in response.headers["permissions-policy"]
    
    def test_the_api_docs_keep_working_without_the_content_policy(self):
        response = client.get("/docs")
        assert response.status_code == 200
        assert "content-security-policy" not in response.headers


class TestAccessLog:
    """Test that tokens stay out of the access log."""
    
    @pytest.mark.parametrize("path, logged", [
        ("/api/unsubscribe/abc-123", "/api/unsubscribe/[token]"),
        ("/api/confirm/abc-123", "/api/confirm/[token]"),
        ("/?unsubscribe=abc-123", "/?unsubscribe=[token]"),
        ("/?confirm=abc-123&x=1", "/?confirm=[token]&x=1"),
        ("/api/unsubscribe-link", "/api/unsubscribe-link"),
        ("/api/forecast/Nairobi", "/api/forecast/Nairobi"),
        ("/api/forecast/S%C3%A3o%20Paulo", "/api/forecast/S%C3%A3o%20Paulo"),
        # The log prints the path still encoded; the routes read it decoded
        ("/api/unsubscribe%2Fabc-123", "/api/unsubscribe/[token]"),
        ("/api/%75nsubscribe/abc-123?x=%C3%A3", "/api/unsubscribe/[token]?x=%C3%A3"),
        ("/?%63onfirm=abc-123", "/?confirm=[token]"),
        ("/api/confirm/abc%0Ad", "/api/confirm/[token]"),
    ])
    def test_tokens_are_hidden(self, path, logged):
        record = logging.LogRecord(
            "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
            ("100.64.0.5:1", "POST", path, "1.1", 200), None
        )
        assert HideTokens().filter(record) is True
        assert record.getMessage() == f'100.64.0.5:1 - "POST {logged} HTTP/1.1" 200'
    
    def test_an_encoded_token_path_reaches_the_route_it_is_hidden_for(self):
        # Why the log filter decodes: the app answers this the same as /api/unsubscribe/abc-123
        response = client.get("/api/unsubscribe%2Fabc-123", follow_redirects=False)
        assert response.status_code == 303


class TestLinkPreview:
    """Test the preview card shown when a link to the site is shared."""
    
    def test_the_page_carries_the_tags_and_the_image_is_served(self):
        page = client.get("/?unsubscribe=abc-123").text
        for tag in ("og:title", "og:description", "og:url", "og:type", "og:site_name"):
            assert f'property="{tag}"' in page
        assert '<meta name="twitter:card" content="summary_large_image">' in page
        assert 'name="twitter:image:alt"' in page
        assert "abc-123" not in page
        
        image_url = re.search(r'property="og:image" content="(https://[^"]+)"', page).group(1)
        image = client.get(image_url.split(".app", 1)[1])
        assert image.status_code == 200
        assert image.headers["content-type"] == "image/png"
        assert len(image.content) < 1_000_000
    
    def test_the_privacy_page_has_its_own_card(self):
        page = client.get("/privacy.html").text
        address = re.search(r'property="og:url" content="([^"]+)"', page).group(1)
        assert address.endswith("/privacy.html")
        assert f'<link rel="canonical" href="{address}">' in page
        assert 'property="og:title" content="Privacy - MoodForecast AI"' in page
        assert 'property="og:image" content="https://' in page
        assert '<meta name="twitter:card" content="summary_large_image">' in page


class TestRateLimits:
    """Test the limits on how often one visitor can use the site."""
    
    def test_the_form_limit_stops_one_visitor_only(self, monkeypatch):
        monkeypatch.setattr(form_limiter, "limit", 1)
        body = {"email": "amina@example.com"}
        first = client.post("/api/unsubscribe-link", json=body, headers={"x-real-ip": "1.1.1.1"})
        second = client.post("/api/unsubscribe-link", json=body, headers={"x-real-ip": "1.1.1.1"})
        other = client.post("/api/unsubscribe-link", json=body, headers={"x-real-ip": "2.2.2.2"})
        
        assert first.status_code == 503  # Email isn't configured here, so it got through to the route
        assert second.status_code == 429
        assert "wait a few minutes" in second.json()["detail"]
        assert second.headers["retry-after"] == "3600"
        assert second.headers["x-content-type-options"] == "nosniff"
        assert other.status_code == 503
    
    def test_the_general_limit_covers_the_api_but_not_the_page(self, monkeypatch):
        monkeypatch.setattr(api_limiter, "limit", 1)
        assert client.get("/api/activities").status_code == 200
        assert client.get("/api/activities").status_code == 429
        assert client.get("/").status_code == 200
        assert client.get("/health").status_code == 200
    
    def test_an_oversized_request_is_refused_unread(self):
        response = client.post("/api/subscribe", content=b"x" * 5000, headers={"content-type": "application/json"})
        assert response.status_code == 413
        assert response.headers["x-content-type-options"] == "nosniff"
    
    def test_a_chunked_request_cant_get_past_the_size_limit(self):
        """A generator body is sent chunked, with no Content-Length to check."""
        response = client.post(
            "/api/subscribe",
            content=(b"x" * 1000 for _ in range(5)),
            headers={"content-type": "application/json"}
        )
        assert "content-length" not in response.request.headers
        assert response.status_code == 413
    
    def test_a_chunked_request_within_the_limit_reaches_the_route(self):
        body = json.dumps({"email": "not-an-address", "location": "Nairobi"}).encode()
        response = client.post(
            "/api/subscribe",
            content=(body[i:i + 8] for i in range(0, len(body), 8)),
            headers={"content-type": "application/json"}
        )
        assert response.status_code == 422


def test_the_apps_info_lines_are_logged_and_httpx_is_quiet():
    assert logging.getLogger("app.services.alerts").getEffectiveLevel() <= logging.INFO
    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING


@pytest.mark.parametrize("path", [
    "/api/forecast/Nairobi",
    "/api/wellbeing/Nairobi",
    "/api/activities/Nairobi",
    "/api/activity/Nairobi?activity=run",
    "/api/random-activity/Nairobi",
])
@pytest.mark.parametrize("failure, status, words", [
    (TimeoutError("slow"), 504, "taking too long"),
    (RuntimeError("down"), 503, "can't be reached"),
    (ValueError("Not usable"), 422, "Not usable"),
    (KeyError("surprise"), 500, "went wrong on our side"),
])
def test_every_weather_route_explains_its_failures(mock_weather, path, failure, status, words):
    mock_weather.get_forecast.side_effect = failure
    mock_weather.get_current.side_effect = failure
    response = client.get(path)
    assert response.status_code == status
    assert words in response.json()["detail"]


def test_the_page_scripts_are_compressed():
    response = client.get("/app.js", headers={"accept-encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"


def test_the_privacy_page_is_linked_and_served():
    assert 'href="privacy.html"' in client.get("/").text
    page = client.get("/privacy.html")
    assert page.status_code == 200
    assert "Unsubscribing deletes your details" in page.text


def test_search_engines_are_kept_out_of_the_api_only():
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert robots.text.splitlines()[:2] == ["User-agent: *", "Disallow: /api/"]
    sitemap_address = robots.text.splitlines()[2].removeprefix("Sitemap: ")
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert sitemap_address in robots.text and sitemap_address.removesuffix("sitemap.xml") + "privacy.html" in sitemap.text
    assert 'rel="canonical"' in client.get("/?confirm=abc").text


def test_the_font_is_served_as_a_font():
    response = client.get("/dm-sans-latin.woff2")
    assert response.status_code == 200
    assert response.headers["content-type"] == "font/woff2"


@pytest.mark.parametrize("url, warned", [
    ("http://localhost:8000", True),
    ("http://127.0.0.1:8000/", True),
    ("https://moodforecast.test", False),
    ("http://moodforecast.test/", False),
    ("moodforecastai-production.up.railway.app", True),
    ("ftp://moodforecast.test", True),
    ("https://", True),
])
def test_email_links_to_this_machine_are_warned_about(monkeypatch, caplog, url, warned):
    monkeypatch.setattr(settings, "public_url", url)
    with patch("app.main.mailer.is_configured", return_value=True):
        warn_if_email_links_are_local()
    assert ("PUBLIC_URL" in caplog.text) is warned


def test_a_site_without_email_is_not_warned_about_its_links(monkeypatch, caplog):
    monkeypatch.setattr(settings, "public_url", "http://localhost:8000")
    with patch("app.main.mailer.is_configured", return_value=False):
        warn_if_email_links_are_local()
    assert "PUBLIC_URL" not in caplog.text


@pytest.mark.parametrize("railway, url, volume, email, warned", [
    ("project", "sqlite:////app/data/moodforecast.db", None, True, True),
    ("project", "postgresql://user:pw@db:5432/railway", None, True, False),
    ("project", "sqlite:////data/moodforecast.db", "/data", True, False),
    ("project", "sqlite:////app/data/moodforecast.db", None, False, False),
    (None, "sqlite:///./moodforecast.db", None, True, False),
])
def test_subscribers_kept_only_in_the_container_are_warned_about(monkeypatch, caplog, railway, url, volume, email, warned):
    """Railway deletes the container's files on every redeploy; locally, a SQLite file is fine."""
    for name, value in (("RAILWAY_PROJECT_ID", railway), ("RAILWAY_VOLUME_MOUNT_PATH", volume)):
        if value:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings, "database_url", url)
    with patch("app.main.mailer.is_configured", return_value=email):
        warn_if_subscribers_would_be_lost()
    assert ("subscribers are deleted on every redeploy" in caplog.text) is warned


@pytest.mark.parametrize("path", ["/api/subscribe", "/api/unsubscribe-link"])
@pytest.mark.parametrize("body, content_type", [
    (b'{"email": "\\ud800", "location": "Nairobi"}', "application/json"),
    (b'{"email": 1e999, "location": "Nairobi"}', "application/json"),
    (b"\xff\xfe", "text/plain"),
])
def test_input_that_cant_be_echoed_is_still_answered_as_invalid(path, body, content_type):
    response = client.post(path, content=body, headers={"content-type": content_type})
    assert response.status_code == 422
    assert all(set(problem) == {"type", "loc", "msg"} for problem in response.json()["detail"])


@pytest.mark.parametrize("location", ["Nairobi\\nBcc: x", "Nairobi\\rKenya", "Nai\\trobi", "Nairobi\\u007f"])
def test_a_location_with_control_characters_is_refused(location):
    response = client.post(
        "/api/subscribe",
        content=f'{{"email": "amina@example.com", "location": "{location}"}}',
        headers={"content-type": "application/json"}
    )
    assert response.status_code == 422
    assert "Enter a place name" in response.json()["detail"][0]["msg"]


@pytest.mark.parametrize("email", ["a,b@example.com", "a;b@example.com", "<a@example.com>", "a(b)@example.com"])
def test_an_address_with_list_punctuation_is_refused(email):
    response = client.post("/api/unsubscribe-link", json={"email": email})
    assert response.status_code == 422


def test_an_address_with_ordinary_punctuation_is_accepted():
    assert normalise_email("Amina.O'Neil+alerts@Example.co.ke") == "amina.o'neil+alerts@example.co.ke"


@pytest.mark.parametrize("path", ["/docs", "/openapi.json"])
def test_search_engines_are_kept_off_the_api_docs(path):
    assert client.get(path).headers["x-robots-tag"] == "noindex"


def test_search_engines_may_index_the_page():
    assert "x-robots-tag" not in client.get("/").headers


def test_startup_and_shutdown_run_the_alert_loop_only_while_the_app_is_up(monkeypatch):
    started, stopped = asyncio.Event(), []
    
    async def alert_loop():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(True)
            raise
    
    monkeypatch.setattr(alerts, "run_alert_loop", alert_loop)
    with patch("app.main.create_tables") as create_tables, \
         patch("app.main.mailer.is_configured", return_value=True), \
         patch("app.main.get_weather_client") as weather_client:
        weather_client.return_value.close = AsyncMock()
        with TestClient(app) as running:
            assert running.get("/health").status_code == 200
            running.portal.call(started.wait)
        assert stopped == [True]
        weather_client.return_value.close.assert_awaited_once()
    create_tables.assert_called_once()


@pytest.mark.asyncio
async def test_addresses_the_limits_no_longer_need_are_forgotten_regularly():
    pauses = []
    
    async def pause(seconds):
        pauses.append(seconds)
        if len(pauses) == 3:
            raise asyncio.CancelledError
    
    with patch("app.main.asyncio.sleep", pause), \
            patch.object(api_limiter, "forget_old") as api, \
            patch.object(form_limiter, "forget_old") as forms, \
            patch.object(place_limiter, "forget_old") as places, \
            patch("app.main.geocoding.forget_old_points") as points, \
            patch("app.main.alerts.forget_old_addresses") as emails, \
            patch("app.main.cache.forget_older_than") as answers:
        with pytest.raises(asyncio.CancelledError):
            await forget_old_addresses()
    
    assert pauses == [FORGET_INTERVAL_SECONDS] * 3
    assert api.call_count == forms.call_count == places.call_count == points.call_count == emails.call_count == 2
    # Kept as long as a forecast can still stand in for a fresh one, and no longer
    answers.assert_called_with(max(STALE_SECONDS, cache.ttl_seconds))
    assert answers.call_count == 2



@pytest.mark.asyncio
async def test_a_failure_to_forget_is_logged_and_does_not_stop_the_forgetting(caplog):
    pauses = []
    
    async def pause(seconds):
        pauses.append(seconds)
        if len(pauses) == 3:
            raise asyncio.CancelledError
    
    with patch("app.main.asyncio.sleep", pause), \
            patch.object(api_limiter, "forget_old", side_effect=[RuntimeError("odd"), None]) as api, \
            patch.object(form_limiter, "forget_old"), \
            patch("app.main.alerts.forget_old_addresses"):
        with pytest.raises(asyncio.CancelledError):
            await forget_old_addresses()
    
    assert api.call_count == 2
    assert "Forgetting old addresses or cached answers failed" in caplog.text


def test_forgetting_runs_while_the_app_is_up_even_without_email(monkeypatch):
    started, stopped = asyncio.Event(), []
    
    async def forget():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(True)
            raise
    
    monkeypatch.setattr("app.main.forget_old_addresses", forget)
    monkeypatch.setattr(alerts, "run_cleanup_loop", AsyncMock())
    with patch("app.main.create_tables"), \
            patch("app.main.mailer.is_configured", return_value=False), \
            patch("app.main.get_weather_client") as weather_client:
        weather_client.return_value.close = AsyncMock()
        with TestClient(app) as running:
            running.portal.call(started.wait)
        assert stopped == [True]


def test_without_email_only_the_cleanup_runs_while_the_app_is_up(monkeypatch):
    started, stopped = asyncio.Event(), []
    
    async def cleanup_loop():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(True)
            raise
    
    monkeypatch.setattr(alerts, "run_alert_loop", AsyncMock(side_effect=AssertionError("started")))
    monkeypatch.setattr(alerts, "run_cleanup_loop", cleanup_loop)
    with patch("app.main.create_tables"), \
         patch("app.main.mailer.is_configured", return_value=False), \
         patch("app.main.get_weather_client") as weather_client:
        weather_client.return_value.close = AsyncMock()
        with TestClient(app) as running:
            running.portal.call(started.wait)
        assert stopped == [True]
    alerts.run_alert_loop.assert_not_called()


def test_the_docs_page_loads_only_pinned_files_checked_by_their_hashes():
    files = [docs.SWAGGER_JS, docs.SWAGGER_CSS]
    page = client.get("/docs")
    assert page.status_code == 200
    for url, digest in files:
        assert re.search(r"@\d+\.\d+\.\d+/", url)
        assert f'"{url}" integrity="{digest}" crossorigin="anonymous"' in page.text
    # Nothing else from another site: no fonts, favicon or validator elsewhere
    other_sites = set(re.findall(r"https?://[^/\"']+", page.text)) - {"https://cdn.jsdelivr.net"}
    assert other_sites == set()


def test_swagger_ui_does_not_send_the_api_description_to_its_validator():
    assert '"validatorUrl": null' in client.get("/docs").text


def test_a_docs_file_that_is_not_where_expected_is_an_error():
    page = docs.get_swagger_ui_html(openapi_url="/openapi.json", title="x", swagger_js_url="https://example.com/s.js")
    with pytest.raises(RuntimeError):
        docs.with_integrity(page, docs.SWAGGER_JS)


def test_the_docs_pages_stay_out_of_the_api_description():
    paths = client.get("/openapi.json").json()["paths"]
    assert "/docs" not in paths and "/redoc" not in paths


def test_there_is_no_redoc_page():
    """ReDoc loads its logo from Redocly's site; /docs covers the API without it."""
    assert client.get("/redoc").status_code == 404


def test_the_subscribe_routes_use_the_database_off_the_event_loop(mock_weather, outbox):
    """A slow or unreachable database must not hold up every other request."""
    engine = memory_engine()
    on_the_loop = []
    
    def checked_engine():
        try:
            asyncio.get_running_loop()
            on_the_loop.append(True)
        except RuntimeError:
            pass  # A worker thread, as it should be
        return engine
    
    with patch("app.routers.subscribe.get_engine", checked_engine):
        assert subscribe_and_confirm(outbox, email="amina@example.com", location="Nairobi").status_code == 200
        assert client.post("/api/unsubscribe-link", json={"email": "amina@example.com"}).status_code == 202
        token = re.search(r"\?unsubscribe=([\w-]+)", outbox[-1][1].get_body(("plain",)).get_content()).group(1)
        assert client.post(f"/api/unsubscribe/{token}").status_code == 200
        assert client.post("/api/confirm/unknown-token").status_code == 404
        # A request whose email fails is removed again, also off the loop
        with patch("app.routers.subscribe.alerts.send_once", AsyncMock(return_value=False)):
            alerts._recently_sent.clear()
            assert client.post("/api/subscribe", json={"email": "ben@example.com", "location": "Nairobi"}).status_code == 202
    assert on_the_loop == []


class TestPlaceAtPoint:
    """POST /api/place: the town at a point, for "Use my location" and the map."""
    
    NAIVASHA = {
        "name": "Naivasha", "region": "Nakuru County", "country": "Kenya", "label": "Naivasha, Nakuru County, Kenya",
        "lat": -0.7167, "lon": 36.4333, "country_code": "KE",
    }
    
    def test_finds_the_place(self):
        with patch("app.routers.locations.place_at", AsyncMock(return_value=dict(self.NAIVASHA))) as lookup:
            response = client.post("/api/place", json={"lat": -0.71234, "lon": 36.43111})
        assert response.status_code == 200
        assert response.json() == {
            "name": "Naivasha", "region": "Nakuru County", "country": "Kenya",
            "label": "Naivasha, Nakuru County, Kenya", "lat": -0.7167, "lon": 36.4333,
        }
        lookup.assert_awaited_once_with(-0.71234, 36.43111)
    
    def test_no_place_there(self):
        with patch("app.routers.locations.place_at", AsyncMock(return_value={"error": "There's no named place there."})):
            response = client.post("/api/place", json={"lat": 0, "lon": -30})
        assert response.status_code == 422
        assert response.json()["detail"] == "There's no named place there."
    
    @pytest.mark.parametrize("body", [
        {"lat": 91, "lon": 0}, {"lat": 0, "lon": -181}, {"lat": "x", "lon": 0}, {"lat": 0},
        {"lat": float("nan"), "lon": 0}, {"lat": float("inf"), "lon": 0},
    ])
    def test_refuses_a_point_that_isnt_one(self, body):
        with patch("app.routers.locations.place_at", AsyncMock()) as lookup:
            response = client.post("/api/place", content=json.dumps(body), headers={"Content-Type": "application/json"})
        assert response.status_code == 422
        lookup.assert_not_awaited()
    
    def test_is_a_post_so_coordinates_stay_out_of_addresses_and_logs(self):
        # GET falls through to the static files, which have no such page
        assert client.get("/api/place", params={"lat": 1, "lon": 2}).status_code in (404, 405)
    
    def test_service_trouble_says_try_again(self):
        with patch("app.routers.locations.place_at", AsyncMock(side_effect=RuntimeError("busy"))):
            assert client.post("/api/place", json={"lat": 1, "lon": 2}).status_code == 503
        with patch("app.routers.locations.place_at", AsyncMock(side_effect=TimeoutError())):
            assert client.post("/api/place", json={"lat": 1, "lon": 2}).status_code == 504
    
    def test_one_visitor_has_a_limit_of_its_own(self, monkeypatch):
        monkeypatch.setattr(place_limiter, "limit", 2)
        with patch("app.routers.locations.place_at", AsyncMock(return_value=dict(self.NAIVASHA))):
            codes = [client.post("/api/place", json={"lat": 1, "lon": 2}).status_code for _ in range(3)]
        assert codes == [200, 200, 429]
        # The rest of the API is unaffected
        assert client.get("/api/alerts").status_code == 200
    
    def test_other_sites_cannot_use_it(self):
        response = client.options("/api/place", headers={
            "Origin": "https://elsewhere.example", "Access-Control-Request-Method": "POST",
        })
        assert response.status_code == 400


def test_shutdown_closes_the_database_connections():
    with patch("app.main.create_tables"), patch("app.main.close_engine") as close_engine, \
         patch("app.main.forget_old_addresses", AsyncMock()), \
         patch("app.main.alerts.run_alert_loop", AsyncMock()), \
         patch("app.main.alerts.run_cleanup_loop", AsyncMock()):
        with TestClient(app):
            close_engine.assert_not_called()
    close_engine.assert_called_once_with()
