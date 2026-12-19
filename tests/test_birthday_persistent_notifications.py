from datetime import date, datetime
from unittest.mock import Mock
import uuid

import pytz

from models import BirthdayNotification, Notification, User


def _account(db, *, dob, name="Friend"):
    token = uuid.uuid4().hex[:12]
    account = User(
        first_name=name, last_name="Birthday", email=f"birthday-{token}@example.com",
        phone_number=f"+2348{uuid.uuid4().int % 10**9:09d}", dob=dob,
        gender="Female", city="Lagos", state="Lagos", country="Nigeria",
        marital_status="Single", is_active=True,
    )
    account.set_password("StrongPassw0rd!")
    db.session.add(account)
    db.session.commit()
    return account


def test_scheduler_saves_one_record_for_person_and_eligible_friend(db, user, monkeypatch):
    from scheduler import check_and_create_birthday_notifications

    today = date(2026, 12, 19)
    user.dob = date(1980, 12, 19)
    user.timezone = "Africa/Lagos"
    friend = _account(db, dob=date(1990, 12, 19))
    stranger = _account(db, dob=date(1992, 12, 19))
    friend.friends.append(user)
    friend.show_age_on_profile = False
    db.session.commit()
    push = Mock(return_value=True)
    monkeypatch.setattr("utils.push_service.send_push_notification", push)

    now = datetime(2026, 12, 19, 10, 0, tzinfo=pytz.UTC)
    check_and_create_birthday_notifications(now)
    check_and_create_birthday_notifications(now)

    assert BirthdayNotification.query.filter_by(
        user_id=user.id, birthday_user_id=user.id, birthday_date=today
    ).count() == 1
    friend_row = BirthdayNotification.query.filter_by(
        user_id=user.id, birthday_user_id=friend.id, birthday_date=today
    ).one()
    assert Notification.query.filter_by(id=friend_row.notification_id).one().type == "birthday_reminder"
    assert BirthdayNotification.query.filter_by(
        user_id=user.id, birthday_user_id=stranger.id, birthday_date=today
    ).count() == 0


def test_birthday_api_hides_age_and_blocked_or_unrelated_users(client, db, user):
    today = date.today()
    user.timezone = "UTC"
    friend = _account(db, dob=date(1990, today.month, today.day))
    friend.show_age_on_profile = False
    blocked = _account(db, dob=date(1988, today.month, today.day))
    stranger = _account(db, dob=date(1985, today.month, today.day))
    user.friends.append(friend)
    user.friends.append(blocked)
    db.session.commit()
    db.session.execute(user._blocked_users.insert().values(
        blocker_id=user.id, blocked_id=blocked.id,
    ))
    db.session.commit()
    with client.session_transaction() as session:
        session["_user_id"] = str(user.id)
        session["_fresh"] = True

    response = client.get("/api/birthdays/today")
    assert response.status_code == 200
    birthdays = response.get_json()["birthdays"]
    assert [item["id"] for item in birthdays] == [friend.id]
    assert birthdays[0]["age"] is None
    for account in (blocked, stranger):
        assert client.post("/api/birthday/wish", json={
            "friend_id": account.id, "message": "Happy birthday!"
        }).status_code == 403


def test_failed_friend_push_retries_with_same_notification_id(db, user, monkeypatch):
    from models import PushSubscription
    from scheduler import ensure_birthday_notification, send_birthday_reminder_push

    friend = _account(db, dob=date(1990, 12, 19))
    db.session.add(PushSubscription(
        user_id=user.id, endpoint=f"https://push.example/{uuid.uuid4().hex}",
        p256dh="key", auth="auth",
    ))
    db.session.commit()
    push = Mock(side_effect=[False, True])
    monkeypatch.setattr("utils.push_service.send_push_notification", push)
    row, notification = ensure_birthday_notification(user, friend, date(2026, 12, 19))
    send_birthday_reminder_push(user, row, notification)
    send_birthday_reminder_push(user, row, notification)
    send_birthday_reminder_push(user, row, notification)
    assert push.call_count == 2
    assert all(call.args[1]["notification_id"] == notification.id for call in push.call_args_list)
    assert BirthdayNotification.query.filter_by(
        user_id=user.id, birthday_user_id=friend.id, birthday_date=date(2026, 12, 19)
    ).count() == 1
    assert db.session.get(BirthdayNotification, row.id).push_sent_at is not None
