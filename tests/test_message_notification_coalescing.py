from datetime import date
import uuid

from models import Message, Notification, User
from utils.message_notification import upsert_unread_message_notification


def _sender(db, name):
    token = uuid.uuid4().hex[:12]
    sender = User(
        first_name=name, last_name="Sender", email=f"sender-{token}@example.com",
        phone_number=f"+2348{uuid.uuid4().int % 10**9:09d}",
        dob=date(1990, 1, 1), gender="Male", city="Lagos", state="Lagos",
        country="Nigeria", marital_status="Single", is_active=True,
    )
    sender.set_password("StrongPassw0rd!")
    db.session.add(sender)
    db.session.commit()
    return sender


def _send(db, sender, recipient, index):
    message = Message(
        sender_id=sender.id, receiver_id=recipient.id,
        content=f"Message {index}", status="sent",
    )
    db.session.add(message)
    db.session.flush()
    notification = upsert_unread_message_notification(sender, recipient.id, message)
    db.session.commit()
    return message.id, notification.id


def test_fifty_messages_from_one_sender_keep_one_unread_notification(db, user):
    sender = _sender(db, "One")
    ids = [_send(db, sender, user, index) for index in range(50)]
    records = Notification.query.filter_by(
        user_id=user.id, actor_id=sender.id, type="message", is_read=False
    ).all()
    assert len(records) == 1
    assert {notification_id for _, notification_id in ids} == {records[0].id}
    assert records[0].entity_id == ids[-1][0]
    assert records[0].message == "One Sender sent you a message"


def test_two_senders_have_separate_unread_rows_and_chat_read_only_one(client, db, user):
    first = _sender(db, "First")
    second = _sender(db, "Second")
    _send(db, first, user, 1)
    _send(db, second, user, 2)
    _send(db, first, user, 3)
    assert Notification.query.filter_by(user_id=user.id, type="message", is_read=False).count() == 2

    with client.session_transaction() as session:
        session["_user_id"] = str(user.id)
        session["_fresh"] = True
    response = client.post(f"/api/messaging/mark-conversation-read/{first.id}")
    assert response.status_code == 200
    assert Notification.query.filter_by(
        user_id=user.id, actor_id=first.id, type="message", is_read=False
    ).count() == 0
    assert Notification.query.filter_by(
        user_id=user.id, actor_id=second.id, type="message", is_read=False
    ).count() == 1
    _send(db, first, user, 4)
    assert Notification.query.filter_by(
        user_id=user.id, actor_id=first.id, type="message", is_read=False
    ).count() == 1
