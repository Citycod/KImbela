"""Tests for Online / Away / Offline presence and session expiration."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

from flask import g

from extensions import db, socketio
from models import User, UserSession
from time_utils import utcnow
from users.user import (
    PRESENCE_AWAY_THRESHOLD_SECONDS,
    PRESENCE_ONLINE_THRESHOLD_SECONDS,
    get_user_presence_status,
)


def _create_user(db, *, is_online=False, last_seen=None, is_active=True):
    token = uuid.uuid4().hex[:8]
    u = User(
        first_name="Presence",
        last_name=token,
        email=f"presence-{token}@example.com",
        phone_number=f"+23480{token[:7]}",
        city="Lagos",
        country="Nigeria",
        dob=date(1994, 4, 12),
        gender="Female",
        is_active=is_active,
        is_online=is_online,
        last_seen=last_seen,
    )
    u.set_password("StrongPass123!")
    db.session.add(u)
    db.session.commit()
    return u


def test_presence_thresholds_online_away_offline_and_missing_last_seen():
    now = utcnow()
    assert (
        get_user_presence_status(
            SimpleNamespace(is_active=True, is_online=True, last_seen=now), now=now
        )
        == "online"
    )
    assert (
        get_user_presence_status(
            SimpleNamespace(
                is_active=True,
                is_online=True,
                last_seen=now - timedelta(seconds=PRESENCE_ONLINE_THRESHOLD_SECONDS),
            ),
            now=now,
        )
        == "online"
    )
    assert (
        get_user_presence_status(
            SimpleNamespace(
                is_active=True,
                is_online=True,
                last_seen=now - timedelta(seconds=PRESENCE_ONLINE_THRESHOLD_SECONDS + 1),
            ),
            now=now,
        )
        == "away"
    )
    assert (
        get_user_presence_status(
            SimpleNamespace(
                is_active=True,
                is_online=True,
                last_seen=now - timedelta(seconds=PRESENCE_AWAY_THRESHOLD_SECONDS),
            ),
            now=now,
        )
        == "away"
    )
    assert (
        get_user_presence_status(
            SimpleNamespace(
                is_active=True,
                is_online=True,
                last_seen=now - timedelta(seconds=PRESENCE_AWAY_THRESHOLD_SECONDS + 1),
            ),
            now=now,
        )
        == "offline"
    )
    # Missing last_seen or is_online=False must never show online
    assert (
        get_user_presence_status(
            SimpleNamespace(is_active=True, is_online=True, last_seen=None), now=now
        )
        == "offline"
    )
    assert (
        get_user_presence_status(
            SimpleNamespace(is_active=True, is_online=False, last_seen=now), now=now
        )
        == "offline"
    )
    # Inactive account must not appear online
    assert (
        get_user_presence_status(
            SimpleNamespace(is_active=False, is_online=True, last_seen=now), now=now
        )
        == "offline"
    )


def test_presence_handles_non_utc_aware_timestamps_correctly():
    now_utc = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
    # 12:58 UTC+1 == 11:58 UTC -> 2 minutes ago -> online
    lagos_tz = timezone(timedelta(hours=1))
    last_seen_lagos = datetime(2026, 12, 3, 12, 58, 0, tzinfo=lagos_tz)

    user = SimpleNamespace(is_active=True, is_online=True, last_seen=last_seen_lagos)
    assert get_user_presence_status(user, now=now_utc) == "online"


def test_login_activity_inactivity_and_logout_lifecycle(client, db, monkeypatch):
    monkeypatch.setattr("authentication.authenticate.send_login_alert_email", lambda *a, **k: None)
    stale_time = utcnow() - timedelta(hours=3)
    account = _create_user(db, is_online=False, last_seen=stale_time)

    # 1. Login marks user online, sets last_seen, creates UserSession
    resp = client.post(
        "/login",
        data={"email": account.email, "password": "StrongPass123!"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    db.session.refresh(account)
    assert account.is_online is True
    assert account.last_seen > stale_time
    assert get_user_presence_status(account) == "online"

    with client.session_transaction() as sess:
        session_id = sess.get("user_session_id")
    assert session_id
    user_session = UserSession.query.filter_by(session_id=session_id).first()
    assert user_session is not None

    # 2. Active request after >60s refreshes last_seen (staying within 300s online window)
    account.last_seen = utcnow() - timedelta(seconds=90)
    db.session.commit()
    g.pop("_login_user", None)
    dash_resp = client.get("/user_dashboard")
    assert dash_resp.status_code == 200
    db.session.refresh(account)
    assert (utcnow() - account.last_seen).total_seconds() < 15
    assert get_user_presence_status(account) == "online"

    # 3. Simulated inactivity transitions to away then offline
    assert (
        get_user_presence_status(
            account, now=account.last_seen + timedelta(minutes=10)
        )
        == "away"
    )
    assert (
        get_user_presence_status(
            account, now=account.last_seen + timedelta(minutes=40)
        )
        == "offline"
    )

    # 4. Logout marks offline and removes UserSession immediately
    g.pop("_login_user", None)
    logout_resp = client.get("/logout", follow_redirects=False)
    assert logout_resp.status_code == 302
    db.session.refresh(account)
    assert account.is_online is False
    assert get_user_presence_status(account) == "offline"
    assert UserSession.query.filter_by(session_id=session_id).first() is None


def test_expired_session_invalidates_auth_and_marks_user_offline(
    app, client, db, monkeypatch
):
    monkeypatch.setattr("authentication.authenticate.send_login_alert_email", lambda *a, **k: None)
    account = _create_user(db, is_online=False, last_seen=utcnow() - timedelta(days=1))

    client.post(
        "/login",
        data={"email": account.email, "password": "StrongPass123!"},
        follow_redirects=False,
    )
    with client.session_transaction() as sess:
        session_id = sess.get("user_session_id")

    user_session = UserSession.query.filter_by(session_id=session_id).one()
    lifetime = app.config["PERMANENT_SESSION_LIFETIME"]
    user_session.last_active = utcnow() - lifetime - timedelta(minutes=5)
    db.session.commit()

    g.pop("_login_user", None)
    resp = client.get("/user_dashboard", follow_redirects=False)
    assert resp.status_code == 302
    assert "/login" in resp.headers.get("Location", "")

    db.session.refresh(account)
    assert account.is_online is False
    assert get_user_presence_status(account) == "offline"
    assert UserSession.query.filter_by(session_id=session_id).first() is None


def test_socketio_connect_heartbeat_and_disconnect_update_presence(app, db):
    account = _create_user(db, is_online=False, last_seen=utcnow() - timedelta(hours=2))
    flask_client = app.test_client()
    with flask_client.session_transaction() as sess:
        sess.clear()
        sess["_user_id"] = str(account.id)
        sess["_fresh"] = True

    socket_client = socketio.test_client(app, flask_test_client=flask_client)
    assert socket_client.is_connected()

    db.session.refresh(account)
    assert account.is_online is True
    assert get_user_presence_status(account) == "online"

    # Simulate stale last_seen then active Socket.IO heartbeat
    account.last_seen = utcnow() - timedelta(minutes=2)
    db.session.commit()
    ack = socket_client.emit("presence_heartbeat", {}, callback=True)
    assert ack["status"] == "ok"
    db.session.refresh(account)
    assert (utcnow() - account.last_seen).total_seconds() < 15

    # Disconnect sets user offline immediately
    socket_client.disconnect()
    db.session.refresh(account)
    assert account.is_online is False
    assert get_user_presence_status(account) == "offline"


def test_multi_tab_socketio_disconnect_keeps_user_online_until_last_tab_closes(app, db):
    account = _create_user(db, is_online=False, last_seen=utcnow() - timedelta(hours=1))
    client_one = app.test_client()
    client_two = app.test_client()
    for fc in (client_one, client_two):
        with fc.session_transaction() as sess:
            sess.clear()
            sess["_user_id"] = str(account.id)
            sess["_fresh"] = True

    sock_one = socketio.test_client(app, flask_test_client=client_one)
    sock_two = socketio.test_client(app, flask_test_client=client_two)
    assert sock_one.is_connected() and sock_two.is_connected()

    db.session.refresh(account)
    assert account.is_online is True

    # Closing first tab leaves second tab active -> user stays online
    sock_one.disconnect()
    db.session.refresh(account)
    assert account.is_online is True
    assert get_user_presence_status(account) == "online"

    # Closing last active tab marks user offline
    sock_two.disconnect()
    db.session.refresh(account)
    assert account.is_online is False
    assert get_user_presence_status(account) == "offline"

    # Reconnecting brings user back online and closing marks offline cleanly
    sock_three = socketio.test_client(app, flask_test_client=client_one)
    assert sock_three.is_connected()
    db.session.refresh(account)
    assert account.is_online is True
    assert get_user_presence_status(account) == "online"

    sock_three.disconnect()
    db.session.refresh(account)
    assert account.is_online is False
    assert get_user_presence_status(account) == "offline"


def test_multi_session_logout_preserves_other_active_session(app, db, monkeypatch):
    monkeypatch.setattr("authentication.authenticate.send_login_alert_email", lambda *a, **k: None)
    account = _create_user(db, is_online=False, last_seen=utcnow() - timedelta(hours=2))

    browser_a = app.test_client()
    browser_b = app.test_client()

    assert browser_a.post(
        "/login",
        data={"email": account.email, "password": "StrongPass123!"},
        follow_redirects=False,
    ).status_code == 302
    g.pop("_login_user", None)
    assert browser_b.post(
        "/login",
        data={"email": account.email, "password": "StrongPass123!"},
        follow_redirects=False,
    ).status_code == 302

    assert UserSession.query.filter_by(user_id=account.id).count() == 2

    # Logging out of browser A preserves active presence for browser B
    g.pop("_login_user", None)
    assert browser_a.get("/logout", follow_redirects=False).status_code == 302
    db.session.refresh(account)
    assert account.is_online is True
    assert get_user_presence_status(account) == "online"
    assert UserSession.query.filter_by(user_id=account.id).count() == 1

    # Logging out of last browser marks user offline
    g.pop("_login_user", None)
    assert browser_b.get("/logout", follow_redirects=False).status_code == 302
    db.session.refresh(account)
    assert account.is_online is False
    assert get_user_presence_status(account) == "offline"
    assert UserSession.query.filter_by(user_id=account.id).count() == 0


def test_idempotent_socketio_handler_registration_without_duplication():
    from flask import Flask
    from flask_socketio import SocketIO
    from socketio_events import SOCKETIO_EVENT_HANDLERS, register_socketio_events

    register_socketio_events(socketio)
    register_socketio_events(socketio)

    handlers = socketio.server.handlers.get("/", {})
    for event_name, handler in SOCKETIO_EVENT_HANDLERS:
        assert event_name in handlers
        registered = handlers[event_name]
        assert registered is handler or getattr(registered, "__wrapped__", None) is handler

    # Simulate repeated application initialization against a standalone SocketIO instance
    local_sio = SocketIO(async_mode="threading")
    for _ in range(2):
        standalone_app = Flask(__name__)
        local_sio.init_app(standalone_app)
        register_socketio_events(local_sio)

    reinit_handlers = local_sio.server.handlers.get("/", {})
    for event_name, handler in SOCKETIO_EVENT_HANDLERS:
        assert event_name in reinit_handlers
        registered = reinit_handlers[event_name]
        assert registered is handler or getattr(registered, "__wrapped__", None) is handler
    assert len(local_sio.handlers) == 0
