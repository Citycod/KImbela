from datetime import datetime, timedelta
from unittest.mock import Mock
from datetime import date
import uuid

from models import Notification, User


def _login(client, user):
    with client.session_transaction() as session:
        session["_user_id"] = str(user.id)
        session["_fresh"] = True


def test_notification_history_keeps_unread_and_older_pages_stable(client, user, db):
    _login(client, user)
    when = datetime(2026, 12, 19, 9)
    rows = [Notification(
        user_id=user.id, actor_id=user.id, type="info", message=f"Update {n}",
        created_at=when, is_read=False,
    ) for n in range(22)]
    db.session.add_all(rows)
    db.session.commit()

    first = client.get("/notifications/all")
    html = first.get_data(as_text=True)
    assert first.status_code == 200
    assert ">Update 21</a>" in html and ">Update 2</a>" in html
    assert ">Update 1</a>" not in html
    assert Notification.query.filter_by(user_id=user.id, is_read=False).count() == 22

    newest = Notification(
        user_id=user.id, actor_id=user.id, type="info", message="New arrival",
        created_at=when + timedelta(minutes=1), is_read=False,
    )
    db.session.add(newest)
    db.session.commit()
    older = client.get(f"/notifications/all?before={rows[2].id}")
    older_html = older.get_data(as_text=True)
    assert ">Update 1</a>" in older_html and ">Update 0</a>" in older_html
    assert ">New arrival</a>" not in older_html
    assert ">Update 2</a>" not in older_html


def test_notification_page_state_returns_new_rows_and_consistent_counts(client, user, db):
    _login(client, user)
    first = Notification(
        user_id=user.id, actor_id=user.id, type="birthday_greeting",
        entity_id=user.id, entity_type="birthday:2026-12-19",
        message="Happy birthday", is_read=False,
    )
    db.session.add(first)
    db.session.commit()
    state = client.get("/api/notifications/page-state?after=0")
    assert state.status_code == 200
    data = state.get_json()
    assert data["total"] == 1 and data["unread"] == 1
    assert [item["id"] for item in data["notifications"]] == [first.id]
    assert data["notifications"][0]["created_at"].endswith("Z")

    read = client.post(f"/notifications/{first.id}/read")
    assert read.status_code == 200
    assert read.get_json()["unread_count"] == 0
    assert db.session.get(Notification, first.id).is_read is True
    state = client.get(f"/api/notifications/page-state?after={first.id}").get_json()
    assert state["total"] == 1 and state["unread"] == 0
    assert state["notifications"] == []


def test_unavailable_post_notification_keeps_row_without_leaking_text(client, user, db):
    _login(client, user)
    record = Notification(
        user_id=user.id, actor_id=user.id, type="new_comment",
        entity_id=99999999, entity_type="post",
        message="Private post details", is_read=False,
    )
    db.session.add(record)
    db.session.commit()
    page = client.get("/notifications/all").get_data(as_text=True)
    state = client.get("/api/notifications/page-state?after=0").get_json()
    assert "Private post details" not in page
    assert "no longer available" in page
    assert state["total"] == 1
    assert state["notifications"][0]["message"] == "This notification is no longer available."


def test_http_message_push_reuses_persistent_notification(client, user, db, monkeypatch):
    token = uuid.uuid4().hex[:12]
    recipient = User(
        first_name="Recipient", last_name="Test",
        email=f"recipient-{token}@example.com",
        phone_number=f"+2348{uuid.uuid4().int % 10**9:09d}",
        dob=date(1990, 1, 1), gender="Female", city="Lagos", state="Lagos",
        country="Nigeria", marital_status="Single", is_active=True,
    )
    recipient.set_password("StrongPassw0rd!")
    db.session.add(recipient)
    user.friends.append(recipient)
    db.session.commit()
    _login(client, user)
    monkeypatch.setattr("messages.messaging.socketio.emit", Mock())
    push = Mock(return_value=True)
    monkeypatch.setattr("utils.push_service.send_push_notification", push)

    response = client.post("/api/messaging/send", json={
        "receiver_id": recipient.id, "content": "Hello from test",
    })
    assert response.status_code == 200
    message_id = response.get_json()["message"]["id"]
    record = Notification.query.filter_by(
        user_id=recipient.id, actor_id=user.id,
        type="message", entity_type="message", entity_id=message_id,
    ).one()
    assert push.call_args.args[1]["notification_id"] == record.id
    assert f"notification_id={record.id}" in push.call_args.args[1]["url"]


def test_page_uses_saved_timezone_and_mark_all_read(client, user, db):
    user.timezone = "Africa/Lagos"
    db.session.add(Notification(
        user_id=user.id, actor_id=user.id, type="info", message="Local time check",
        created_at=datetime(2026, 12, 19, 9), is_read=False,
    ))
    db.session.commit()
    _login(client, user)
    page = client.get("/notifications/all").get_data(as_text=True)
    assert "Dec 19, 2026 at 10:00 AM" in page
    assert 'id="mark-all-notifications-read"' in page
    response = client.post("/notifications/mark_all_read")
    assert response.status_code == 200
    assert response.get_json()["unread_count"] == 0
    assert Notification.query.filter_by(user_id=user.id, is_read=False).count() == 0


def test_page_state_returns_at_most_fifty_without_gaps(client, user, db):
    _login(client, user)
    db.session.add_all([
        Notification(user_id=user.id, actor_id=user.id, type="info",
                     message=f"Batch {index}", is_read=False)
        for index in range(55)
    ])
    db.session.commit()
    first = client.get("/api/notifications/page-state?after=0").get_json()
    assert len(first["notifications"]) == 50
    cursor = max(row["id"] for row in first["notifications"])
    second = client.get(f"/api/notifications/page-state?after={cursor}").get_json()
    assert len(second["notifications"]) == 5
    assert len({row["id"] for row in first["notifications"] + second["notifications"]}) == 55


def test_page_state_refreshes_existing_message_without_a_new_id(client, user, db):
    from tests.test_message_notification_coalescing import _sender, _send

    sender = _sender(db, "Polling")
    _, notification_id = _send(db, sender, user, 1)
    _login(client, user)
    initial = client.get(f"/api/notifications/page-state?after=0&known={notification_id}").get_json()
    assert [row["id"] for row in initial["notifications"]] == [notification_id]
    original_time = initial["updates"][0]["created_at"]

    _, same_notification_id = _send(db, sender, user, 2)
    assert same_notification_id == notification_id
    notification = db.session.get(Notification, notification_id)
    notification.message = "Polling Sender sent another message"
    notification.created_at = datetime(2026, 12, 30, 12, 0)
    other_user_notification = Notification(
        user_id=sender.id, actor_id=user.id, type="info",
        message="Only the sender may see this", is_read=False,
    )
    db.session.add(other_user_notification)
    db.session.commit()

    state = client.get(
        f"/api/notifications/page-state?after={notification_id}&known={notification_id},{other_user_notification.id}"
    ).get_json()
    assert state["notifications"] == []
    assert len(state["updates"]) == 1
    refreshed = state["updates"][0]
    assert refreshed["id"] == notification_id
    assert refreshed["message"] == "Polling Sender sent another message"
    assert refreshed["created_at"] != original_time
    assert refreshed["display_time"] == "Dec 30, 2026 at 12:00 PM"
    assert refreshed["is_read"] is False

    notification.is_read = True
    notification.created_at = None
    db.session.commit()
    state = client.get(f"/api/notifications/page-state?after={notification_id}&known={notification_id}").get_json()
    assert state["updates"][0]["is_read"] is True
    assert state["updates"][0]["created_at"] is None
    assert state["updates"][0]["display_time"] is None
