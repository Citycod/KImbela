"""One unread notification per conversation sender and recipient."""

from sqlalchemy.exc import IntegrityError

from extensions import db
from models import Notification
from time_utils import utcnow


def upsert_unread_message_notification(sender, recipient_id, message):
    """Call inside the same transaction that saves the message."""
    query = Notification.query.filter_by(
        user_id=recipient_id, actor_id=sender.id, type="message", is_read=False,
    )
    notification = query.populate_existing().with_for_update().first()
    if notification is None:
        try:
            with db.session.begin_nested():
                notification = Notification(
                    user_id=recipient_id, actor_id=sender.id, type="message",
                    entity_type="message", message="",
                )
                db.session.add(notification)
                db.session.flush()
        except IntegrityError:
            notification = query.populate_existing().with_for_update().one()
    notification.message = f"{sender.full_name} sent you a message"
    notification.entity_id = message.id
    notification.created_at = utcnow()
    db.session.flush()
    return notification


def mark_conversation_notification_read(recipient_id, sender_id):
    """Mark the conversation's current notification read in the caller's transaction."""
    return Notification.query.filter_by(
        user_id=recipient_id, actor_id=sender_id, type="message", is_read=False,
    ).update({"is_read": True}, synchronize_session=False)
