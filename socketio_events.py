import json
import logging
import threading
from datetime import datetime, timedelta
from flask import request, session, url_for
from flask_login import current_user
from flask_socketio import emit, join_room, leave_room
import traceback

from extensions import cache, db, socketio
from models import Message, Notification, User
from time_utils import utcnow

print("[INFO] Socket.IO event handlers loading...")

_presence_lock = threading.RLock()
_active_socket_sids = {}  # user_id -> set[sid]
_sid_metadata = {}  # sid -> (user_id, session_id)


def register_socket_presence(user_id, sid, session_id=None):
    """Track an active Socket.IO connection sid for user_id."""
    if not user_id or not sid:
        return 0
    with _presence_lock:
        sids = _active_socket_sids.setdefault(user_id, set())
        sids.add(sid)
        _sid_metadata[sid] = (user_id, session_id)
        return len(sids)


def unregister_socket_presence(sid):
    """Remove sid from active Socket.IO tracking and return (user_id, session_id, remaining)."""
    if not sid:
        return None, None, 0
    with _presence_lock:
        meta = _sid_metadata.pop(sid, None)
        if not meta:
            return None, None, 0
        user_id, session_id = meta
        sids = _active_socket_sids.get(user_id)
        if sids:
            sids.discard(sid)
            if not sids:
                _active_socket_sids.pop(user_id, None)
                return user_id, session_id, 0
            return user_id, session_id, len(sids)
        return user_id, session_id, 0


def has_active_socket_connections(user_id, *, exclude_session_id=None):
    """Return True if user_id has at least one active tracked Socket.IO connection."""
    if not user_id:
        return False
    with _presence_lock:
        sids = _active_socket_sids.get(user_id)
        if not sids:
            return False
        if exclude_session_id is None:
            return len(sids) > 0
        for sid in sids:
            _, sess_id = _sid_metadata.get(sid, (None, None))
            if sess_id != exclude_session_id:
                return True
        return False


def clear_socket_session_presence(user_id, session_id):
    """Remove tracked sids tied to a specific logged-out HTTP session."""
    if not user_id or not session_id:
        return 0
    removed = 0
    with _presence_lock:
        sids = _active_socket_sids.get(user_id)
        if not sids:
            return 0
        to_remove = [
            sid for sid in list(sids)
            if _sid_metadata.get(sid, (None, None))[1] == session_id
        ]
        for sid in to_remove:
            sids.discard(sid)
            _sid_metadata.pop(sid, None)
            removed += 1
        if not sids:
            _active_socket_sids.pop(user_id, None)
    return removed


def has_other_active_presence(user_id, *, exclude_session_id=None, now=None):
    """Return True if another active Socket.IO connection or recent UserSession exists."""
    if not user_id:
        return False
    if has_active_socket_connections(user_id, exclude_session_id=exclude_session_id):
        return True

    from models import UserSession
    from users.user import PRESENCE_ONLINE_THRESHOLD_SECONDS

    effective_now = now or utcnow()
    cutoff = effective_now - timedelta(seconds=PRESENCE_ONLINE_THRESHOLD_SECONDS)
    query = UserSession.query.filter(
        UserSession.user_id == user_id,
        UserSession.last_active >= cutoff,
    )
    if exclude_session_id:
        query = query.filter(UserSession.session_id != exclude_session_id)
    return query.first() is not None


def _touch_socket_presence(*, online=True, throttle_seconds=0):
    """Update Socket.IO user presence and active UserSession timestamp safely."""
    if not current_user.is_authenticated:
        return
    now = utcnow()
    if online and throttle_seconds > 0:
        last_seen = getattr(current_user, "last_seen", None)
        if (
            getattr(current_user, "is_online", False)
            and last_seen is not None
            and (now - last_seen).total_seconds() < throttle_seconds
        ):
            return
    current_user.is_online = bool(online)
    current_user.last_seen = now
    session_id = session.get("user_session_id")
    if session_id:
        from models import UserSession

        if online:
            UserSession.query.filter_by(
                session_id=session_id, user_id=current_user.id
            ).update({"last_active": now}, synchronize_session=False)
    db.session.commit()


# WebSocket connection handler with better error handling
def handle_connect():
    """Handle user connection"""
    try:
        if not current_user.is_authenticated:
            print(f"[WARN] Unauthenticated connection attempt: {request.sid}")
            return False

        user_id = current_user.id
        session_id = session.get("user_session_id")

        # Join user's personal room and track active socket sid
        join_room(f"user_{user_id}")
        register_socket_presence(user_id, getattr(request, "sid", None), session_id=session_id)
        print(f"[OK] User {user_id} connected (sid: {request.sid})")

        # Update online status
        _touch_socket_presence(online=True)

        # Notify friends
        notify_friends_online(user_id)

        emit(
            "connected",
            {
                "status": "authenticated",
                "user_id": user_id,
                "timestamp": utcnow().isoformat(),
            },
        )

    except Exception as e:
        db.session.rollback()
        print(f"[ERROR] Connection error: {e}")
        return False


def handle_user_connected(data=None):
    """Handle client-emitted user_connected lifecycle event."""
    try:
        if not current_user.is_authenticated:
            return
        join_room(f"user_{current_user.id}")
        register_socket_presence(
            current_user.id,
            getattr(request, "sid", None),
            session_id=session.get("user_session_id"),
        )
        _touch_socket_presence(online=True)
    except Exception as e:
        db.session.rollback()
        print(f"[ERROR] user_connected error: {e}")


def handle_presence_heartbeat(data=None):
    """Refresh active Socket.IO user presence timestamp."""
    try:
        if not current_user.is_authenticated:
            return {"status": "unauthenticated"}
        register_socket_presence(
            current_user.id,
            getattr(request, "sid", None),
            session_id=session.get("user_session_id"),
        )
        _touch_socket_presence(online=True, throttle_seconds=30)
        return {"status": "ok", "timestamp": utcnow().isoformat()}
    except Exception as e:
        db.session.rollback()
        print(f"[ERROR] presence_heartbeat error: {e}")
        return {"status": "error"}


def handle_disconnect():
    """Handle user disconnect without marking other active tabs/sessions offline."""
    try:
        sid = getattr(request, "sid", None)
        tracked_user_id, tracked_session_id, remaining_sids = unregister_socket_presence(sid)

        if current_user.is_authenticated:
            user_id = current_user.id
            active_session_id = session.get("user_session_id") or tracked_session_id
            now = utcnow()
            still_active = (
                remaining_sids > 0
                or has_other_active_presence(
                    user_id,
                    exclude_session_id=active_session_id,
                    now=now,
                )
            )
            if still_active:
                current_user.is_online = True
                current_user.last_seen = now
                db.session.commit()
                print(
                    f"[INFO] Socket disconnected for user {user_id}, keeping online "
                    f"(remaining_sids={remaining_sids})"
                )
                return

            # Update online status only when no other active session/socket remains
            _touch_socket_presence(online=False)

            # Notify friends
            notify_friends_offline(user_id)

            print(f"[INFO] User {user_id} disconnected")
        elif tracked_user_id is not None and remaining_sids == 0:
            now = utcnow()
            if not has_other_active_presence(
                tracked_user_id,
                exclude_session_id=tracked_session_id,
                now=now,
            ):
                user = db.session.get(User, tracked_user_id)
                if user is not None:
                    user.is_online = False
                    user.last_seen = now
                    db.session.commit()

    except Exception as e:
        db.session.rollback()
        print(f"[ERROR] Disconnect error: {e}")


def notify_friends_online(user_id):
    """Notify user's friends that they're online"""
    try:
        user = User.query.get(user_id)
        if not user:
            return

        for friend in user.friends:
            if user.can_interact_with(friend):
                emit(
                    "friend_online",
                    {
                        "user_id": user_id,
                        "user_name": user.full_name,
                        "timestamp": utcnow().isoformat(),
                    },
                    room=f"user_{friend.id}",
                )

    except Exception as e:
        print(f"[ERROR] Error notifying friends online: {e}")


def notify_friends_offline(user_id):
    """Notify user's friends that they're offline"""
    try:
        user = User.query.get(user_id)
        if not user:
            return

        for friend in user.friends:
            if user.can_interact_with(friend):
                emit(
                    "friend_offline",
                    {
                        "user_id": user_id,
                        "user_name": user.full_name,
                        "timestamp": utcnow().isoformat(),
                    },
                    room=f"user_{friend.id}",
                )

    except Exception as e:
        print(f"[ERROR] Error notifying friends offline: {e}")


# Test endpoint
def handle_ping(data=None):
    """Test ping endpoint"""
    print(f"[INFO] Ping received from {request.sid}")
    return {
        "status": "ok",
        "message": "pong",
        "timestamp": utcnow().isoformat(),
        "user_id": current_user.id if current_user.is_authenticated else None,
        "socket_id": request.sid,
    }


# Messaging handlers (keep your existing ones)
def handle_join_chat(data):
    """Join a chat room"""
    try:
        if not current_user.is_authenticated:
            return

        friend_id = data.get("friend_id")
        if not friend_id:
            return

        # Create unique room name
        room = (
            f"chat_{min(current_user.id, friend_id)}_{max(current_user.id, friend_id)}"
        )
        join_room(room)

        print(f"[INFO] User {current_user.id} joined chat room: {room}")

    except Exception as e:
        print(f"[ERROR] Join chat error: {e}")


def handle_send_message(data):
    """Handle sending a message via Socket.IO"""
    try:
        if not current_user.is_authenticated:
            return

        receiver_id = data.get("receiver_id")
        content = data.get("content", "").strip()
        message_type = data.get("type", "text")
        metadata = data.get("metadata", {})
        temp_id = data.get("temp_id")

        if not receiver_id or (not content and message_type == "text"):
            return

        friend = User.query.get(receiver_id)
        if not friend:
            return

        # Check permissions
        if not current_user.can_interact_with(
            friend
        ) or not current_user.is_friend_with(friend):
            return

        from users.user import is_user_online

        message = Message(
            sender_id=current_user.id,
            receiver_id=receiver_id,
            content=content,
            message_type=message_type,
            message_data=metadata if metadata else None,
            status="delivered" if is_user_online(friend) else "sent",
        )
        _touch_socket_presence(online=True, throttle_seconds=60)

        try:
            db.session.add(message)
            db.session.flush()
            notification = Notification(
                user_id=receiver_id,
                actor_id=current_user.id,
                type="message",
                entity_id=message.id,
                entity_type="message",
                message=f"{current_user.full_name} sent you a message",
            )
            db.session.add(notification)
            db.session.commit()
        except Exception:
            db.session.rollback()
            traceback.print_exc()
            print("[ERROR] Error saving Socket.IO message to db")
            return

        try:
            cache.delete(f"notification_count_{receiver_id}")
        except Exception as exc:
            logging.warning("Message notification cache unavailable: %s", exc)

        # Prepare message data
        message_data = {
            "id": message.id,
            "sender_id": message.sender_id,
            "receiver_id": message.receiver_id,
            "content": message.content,
            "message_type": message.message_type,
            "metadata": metadata,
            "timestamp": message.timestamp.isoformat(),
            "status": message.status,
            "sender_name": current_user.full_name,
            "sender_avatar": current_user.profile_pic
            or url_for("static", filename="assets/img/default-avatar.png"),
            "temp_id": temp_id,
        }

        try:
            socketio.emit("new_message", message_data, room=f"user_{receiver_id}")
            socketio.emit("new_message", message_data, room=f"user_{current_user.id}")
        except Exception:
            traceback.print_exc()
            print("[ERROR] Failed to emit persisted Socket.IO message")

        # is_online is account-global and cannot identify the active device or
        # conversation, so it is not safe as a push-suppression signal.
        try:
            from utils.push_service import send_push_notification

            push_logger = logging.getLogger("utils.push_service")
            push_logger.info(
                "Message persisted message_id=%s recipient_user_id=%s "
                "push_event_type=message transport=socketio",
                message.id,
                receiver_id,
            )
            push_logger.info(
                "Push decision evaluated message_id=%s recipient_user_id=%s "
                "push_event_type=message decision=send",
                message.id,
                receiver_id,
            )
            push_payload = {
                "title": f"New message from {current_user.full_name}",
                "body": content[:100] + ("..." if len(content) > 100 else ""),
                "url": url_for(
                    "user.user_dashboard", chat=current_user.id,
                    notification_id=notification.id,
                ),
                "notification_id": notification.id,
                "avatar": current_user.profile_pic
                or url_for("static", filename="assets/img/default-avatar.png"),
                "event_type": "message",
                "tag": f"message-{current_user.id}",
                "renotify": True,
            }
            push_logger.info(
                "Push helper invoked message_id=%s recipient_user_id=%s "
                "push_event_type=message transport=socketio",
                message.id,
                receiver_id,
            )
            send_push_notification(receiver_id, push_payload)
        except Exception:
            traceback.print_exc()
            print("[ERROR] Push notification failed for persisted Socket.IO message")
        # Also emit to chat room
        # room = f'chat_{min(current_user.id, receiver_id)}_{max(current_user.id, receiver_id)}'
        # socketio.emit('new_message', message_data, room=room)

    except Exception as e:
        print(f"[ERROR] Error sending message via Socket.IO: {e}")
        db.session.rollback()


# Add these to your socketio_events.py


def handle_typing_start(data):
    """Handle typing start"""
    try:
        receiver_id = data.get("receiver_id")
        if not receiver_id:
            return

        emit(
            "typing_start",
            {
                "user_id": current_user.id,
                "user_name": current_user.full_name,
                "timestamp": utcnow().isoformat(),
            },
            room=f"user_{receiver_id}",
        )

    except Exception as e:
        print(f"[ERROR] Typing start error: {e}")


def handle_typing_stop(data):
    """Handle typing stop"""
    try:
        receiver_id = data.get("receiver_id")
        if not receiver_id:
            return

        emit(
            "typing_stop",
            {"user_id": current_user.id, "timestamp": utcnow().isoformat()},
            room=f"user_{receiver_id}",
        )

    except Exception as e:
        print(f"[ERROR] Typing stop error: {e}")


def handle_message_read(data):
    """Handle message read"""
    try:
        message_id = data.get("message_id")
        sender_id = data.get("sender_id")

        if not message_id or not sender_id:
            return

        # Update message status in database
        message = Message.query.get(message_id)
        if message and message.receiver_id == current_user.id:
            message.status = "read"
            db.session.commit()

            # Notify sender
            emit(
                "message_read",
                {"message_id": message_id, "timestamp": utcnow().isoformat()},
                room=f"user_{sender_id}",
            )

    except Exception as e:
        print(f"[ERROR] Message read error: {e}")
        db.session.rollback()


def handle_user_online(data):
    """Handle user online status"""
    try:
        user_id = data.get("user_id")
        if not user_id or user_id != current_user.id:
            return

        # Update user status
        current_user.is_online = True
        current_user.last_seen = utcnow()
        db.session.commit()

        # Notify friends
        for friend in current_user.friends:
            if current_user.can_interact_with(friend):
                emit(
                    "user_online",
                    {
                        "user_id": current_user.id,
                        "user_name": current_user.full_name,
                        "timestamp": utcnow().isoformat(),
                    },
                    room=f"user_{friend.id}",
                )

    except Exception as e:
        print(f"[ERROR] User online error: {e}")
        db.session.rollback()


def handle_user_offline(data):
    """Handle user offline status"""
    try:
        user_id = data.get("user_id")
        if not user_id or user_id != current_user.id:
            return

        # Update user status
        current_user.is_online = False
        current_user.last_seen = utcnow()
        db.session.commit()

        # Notify friends
        for friend in current_user.friends:
            if current_user.can_interact_with(friend):
                emit(
                    "user_offline",
                    {
                        "user_id": current_user.id,
                        "user_name": current_user.full_name,
                        "timestamp": utcnow().isoformat(),
                    },
                    room=f"user_{friend.id}",
                )

    except Exception as e:
        print(f"[ERROR] User offline error: {e}")
        db.session.rollback()


def handle_message_reaction(data):
    """Handle message reactions"""
    try:
        if not current_user.is_authenticated:
            return

        message_id = data.get("message_id")
        reaction = data.get("reaction")
        receiver_id = data.get("receiver_id")

        if not message_id or not reaction or not receiver_id:
            return

        # Update message metadata with reaction
        message = Message.query.get(message_id)
        if message:
            # Parse existing metadata
            metadata = json.loads(message.metadata) if message.metadata else {}
            reactions = metadata.get("reactions", {})

            # Add/update reaction
            if reaction in reactions:
                if current_user.id in reactions[reaction]:
                    reactions[reaction].remove(current_user.id)
                    if not reactions[reaction]:
                        del reactions[reaction]
                else:
                    reactions[reaction].append(current_user.id)
            else:
                reactions[reaction] = [current_user.id]

            metadata["reactions"] = reactions
            message.metadata = json.dumps(metadata)
            db.session.commit()

            # Emit reaction update
            emit(
                "message_reaction",
                {
                    "message_id": message_id,
                    "reaction": reaction,
                    "user_id": current_user.id,
                    "action": (
                        "added"
                        if current_user.id in reactions.get(reaction, [])
                        else "removed"
                    ),
                },
                room=f"user_{receiver_id}",
            )
            emit(
                "message_reaction",
                {
                    "message_id": message_id,
                    "reaction": reaction,
                    "user_id": current_user.id,
                    "action": (
                        "added"
                        if current_user.id in reactions.get(reaction, [])
                        else "removed"
                    ),
                },
                room=f"user_{current_user.id}",
            )

    except Exception as e:
        print(f"[ERROR] Message reaction error: {e}")
        db.session.rollback()


def handle_mark_as_read(data):
    message_id = data.get("message_id")
    sender_id = data.get("sender_id")

    # Mark message as read in database
    message = Message.query.get(message_id)
    if message and message.receiver_id == current_user.id:
        message.is_read = True
        db.session.commit()

        # Notify sender that message was read
        emit("message_read", {"message_id": message_id}, room=f"user_{sender_id}")


def handle_friend_request_sent(data):
    """Notify user when friend request is sent to them"""
    receiver_id = data.get("receiver_id")
    sender_id = data.get("sender_id")

    # Emit to the receiver
    emit(
        "friend_request_update",
        {
            "type": "request_sent",
            "sender_id": sender_id,
            "message": f"{current_user.full_name} sent you a friend request",
        },
        room=f"user_{receiver_id}",
    )


def handle_friend_request_cancelled(data):
    """Notify user when friend request is cancelled"""
    receiver_id = data.get("receiver_id")
    sender_id = data.get("sender_id")

    # Emit to the receiver
    emit(
        "friend_request_update",
        {
            "type": "request_cancelled",
            "sender_id": sender_id,
            "message": f"{current_user.full_name} cancelled their friend request",
        },
        room=f"user_{receiver_id}",
    )


def handle_friend_request_accepted(data):
    """Notify user when friend request is accepted"""
    user_id = data.get("user_id")
    friend_id = data.get("friend_id")

    # Emit to both users
    emit(
        "friend_request_update",
        {
            "type": "request_accepted",
            "friend_id": friend_id,
            "message": f"You are now friends with {current_user.full_name}",
        },
        room=f"user_{user_id}",
    )

    emit(
        "friend_request_update",
        {
            "type": "request_accepted",
            "friend_id": user_id,
            "message": f"You are now friends with {User.query.get(user_id).full_name}",
        },
        room=f"user_{friend_id}",
    )


SOCKETIO_EVENT_HANDLERS = (
    ("connect", handle_connect),
    ("user_connected", handle_user_connected),
    ("presence_heartbeat", handle_presence_heartbeat),
    ("disconnect", handle_disconnect),
    ("ping", handle_ping),
    ("join_chat", handle_join_chat),
    ("send_message", handle_send_message),
    ("typing_start", handle_typing_start),
    ("typing_stop", handle_typing_stop),
    ("message_read", handle_message_read),
    ("user_online", handle_user_online),
    ("user_offline", handle_user_offline),
    ("message_reaction", handle_message_reaction),
    ("mark_as_read", handle_mark_as_read),
    ("friend_request_sent", handle_friend_request_sent),
    ("friend_request_cancelled", handle_friend_request_cancelled),
    ("friend_request_accepted", handle_friend_request_accepted),
)


def register_socketio_events(socketio_instance=None):
    """Register all Socket.IO handlers idempotently without module reloading."""
    target = socketio_instance or socketio
    server = getattr(target, "server", None)
    existing_server_handlers = (
        server.handlers.get("/", {}) if server is not None else {}
    )
    existing_queued = {
        (msg, getattr(fn, "__wrapped__", fn))
        for msg, fn, ns in getattr(target, "handlers", ())
        if (ns or "/") == "/"
    }

    for event_name, handler in SOCKETIO_EVENT_HANDLERS:
        if server is not None:
            registered = existing_server_handlers.get(event_name)
            if registered is not None and (
                registered is handler
                or getattr(registered, "__wrapped__", None) is handler
            ):
                continue
            target.on_event(event_name, handler)
        else:
            if (event_name, handler) in existing_queued:
                continue
            target.on_event(event_name, handler)


register_socketio_events(socketio)
