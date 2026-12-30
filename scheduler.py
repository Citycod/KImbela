from time_utils import utcnow
# scheduler.py - OPTIMIZED VERSION
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from contextlib import contextmanager
from datetime import datetime, timedelta
import logging
import os
import signal
import threading
import time
from flask import current_app
from extensions import db
from datetime import datetime, date
from models import User, BirthdayNotification, db
from apscheduler.schedulers.background import BackgroundScheduler
from tzlocal import get_localzone


logger = logging.getLogger(__name__)
scheduler = None
preview_notification_scheduler = None
preview_notification_scheduler_lock = threading.Lock()
AI_PERSONA_ACTIVITY_INTERVAL_HOURS = 24
AI_ACTIVITY_STARTUP_DELAY = timedelta(minutes=1)
AI_MEMBERSHIP_ACTIVITY_LOCK = threading.Lock()


def ai_activity_startup_time(scheduler_timezone, now=None):
    """Return the aware scheduler-local time for the first AI activity pass."""
    current_time = now or datetime.now(scheduler_timezone)
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise ValueError("AI activity scheduler time must be timezone-aware")
    return current_time.astimezone(scheduler_timezone) + AI_ACTIVITY_STARTUP_DELAY


def execute_one_feed_ai_action(personas, actions=None):
    """Run at most one requested feed AI action in the supplied persona order."""
    import random

    from ai_action_engine import (
        execute_persona_comment,
        execute_persona_post,
        prepare_persona_post_draft,
    )
    from ai_controls import (
        automation_eligibility,
        get_profile_config,
        reply_is_due,
    )
    from models import Comment, Post, User

    actions = set(actions or ("reply", "post"))
    personas = list(personas)

    # Human replies take priority over creating a new feed post.
    if "reply" in actions:
        for persona in personas:
            config = get_profile_config(persona)
            reply_allowed, _ = automation_eligibility(persona, "reply")
            if not reply_allowed:
                continue
            if random.randint(1, 100) > config["reply_probability"]:
                continue
            source_comments = (
                Comment.query.join(Post, Comment.post_id == Post.id)
                .join(User, Comment.author_id == User.id)
                .filter(
                    Post.group_id.is_(None),
                    Post.author_id == persona.user_id,
                    Comment.author_id != persona.user_id,
                    User.is_ai_persona.is_(False),
                )
                .order_by(Comment.created_at.desc())
                .limit(20)
                .all()
            )
            for comment in source_comments:
                if not reply_is_due(persona, comment):
                    continue
                if execute_persona_comment(
                    persona,
                    comment.post,
                    source_comment=comment,
                ):
                    return True

    if "post" in actions:
        for persona in personas:
            config = get_profile_config(persona)
            if not config.get("allow_general_feed_posts", True):
                logger.info(
                    "AI feed post skipped: persona=%s reason=feed_posting_disabled",
                    persona.id,
                )
                continue
            topics = persona.interests or ["socializing", "daily life"]
            topic = random.choice(topics)

            if config["posting_mode"] == "approval":
                if prepare_persona_post_draft(persona, topic):
                    return True
            else:
                post_allowed, reason = automation_eligibility(persona, "post")
                if post_allowed and execute_persona_post(persona, topic):
                    return True
                logger.info(
                    "AI feed post skipped: persona=%s reason=%s",
                    persona.id,
                    "post_execution_failed" if post_allowed else reason,
                )

    return False


def run_one_ai_action(personas, feed_first=None):
    """Run one human-priority action, preferring quiet-group posts over feed posts."""
    from ai_group_action_engine import execute_next_group_action

    personas = list(personas)
    if execute_next_group_action(personas, actions=("reply",)):
        return True
    if execute_one_feed_ai_action(personas, actions=("reply",)):
        return True
    if execute_next_group_action(personas, actions=("comment",)):
        return True
    if execute_next_group_action(personas, actions=("post",)):
        return True
    return execute_one_feed_ai_action(personas, actions=("post",))


def run_ai_persona_activity_once(app):
    """Run one bounded, observable AI activity pass in the dedicated process."""
    with app.app_context():
        try:
            from ai_controls import order_personas_by_last_post
            from ai_group_action_engine import run_scheduled_group_sessions
            from ai_service import provider_runtime_summary
            from models import AIPersona
            from utils.ai_group_membership import sync_ai_group_memberships

            inserted = sync_ai_group_memberships()
            db.session.commit()
            persona_ids = [
                persona_id
                for (persona_id,) in db.session.query(AIPersona.id)
                .filter(AIPersona.is_active.is_(True))
                .order_by(AIPersona.id.asc())
                .all()
            ]
            provider_config = provider_runtime_summary()
            logger.info(
                "AI persona activity pass started: active_personas=%s "
                "memberships_inserted=%s providers=%s groq_model=%s",
                len(persona_ids),
                inserted,
                ",".join(provider_config["fallback_chain"]),
                provider_config["groq_model"],
            )
            if not persona_ids:
                logger.warning(
                    "AI persona activity pass stopped: reason=no_active_personas"
                )
                return {
                    "active_personas": 0,
                    "memberships_inserted": inserted,
                    "group_slots_completed": 0,
                    "feed_action_completed": False,
                }

            group_personas = AIPersona.query.filter(
                AIPersona.id.in_(persona_ids),
                AIPersona.is_active.is_(True),
            ).all()
            ordered_group_personas = order_personas_by_last_post(group_personas)
            completed_slots = run_scheduled_group_sessions(ordered_group_personas)

            # Group activity may commit, roll back, or remove its scoped session.
            # Keep only stable IDs across the phase boundary and bind fresh ORM
            # instances before opportunistic feed/reply processing.
            feed_personas = AIPersona.query.filter(
                AIPersona.id.in_(persona_ids),
                AIPersona.is_active.is_(True),
            ).all()
            ordered_feed_personas = order_personas_by_last_post(feed_personas)
            feed_completed = execute_one_feed_ai_action(
                ordered_feed_personas, actions=("reply", "post")
            )
            result = {
                "active_personas": len(persona_ids),
                "memberships_inserted": inserted,
                "group_slots_completed": completed_slots,
                "feed_action_completed": bool(feed_completed),
            }
            logger.info("AI persona activity pass completed: %s", result)
            return result
        except Exception:
            db.session.rollback()
            logger.exception("AI persona activity pass failed")
            # Let APScheduler record a failed execution instead of reporting
            # success after application-level failure logging.
            raise


def observed_birthday_date(dob, year):
    """Treat February 29 as February 28 in a non-leap year."""
    try:
        return date(year, dob.month, dob.day)
    except ValueError:
        if (dob.month, dob.day) == (2, 29):
            return date(year, 2, 28)
        raise


def birthday_people_on(day):
    """Find active birthdays once for a recipient's local calendar date."""
    clauses = [db.extract("month", User.dob) == day.month,
               db.extract("day", User.dob) == day.day]
    query = User.query.filter(User.is_active.is_(True), User.dob.isnot(None))
    if day.month == 2 and day.day == 28:
        from calendar import isleap
        if not isleap(day.year):
            from sqlalchemy import or_, and_
            query = query.filter(or_(
                and_(*clauses),
                and_(db.extract("month", User.dob) == 2,
                     db.extract("day", User.dob) == 29),
            ))
            return query.order_by(User.id).all()
    return query.filter(*clauses).order_by(User.id).all()


def eligible_birthday_people(member, birthday_date, candidates=None):
    """Everyone with a birthday today whom this member has not blocked."""
    from sqlalchemy import or_

    candidates = candidates if candidates is not None else birthday_people_on(birthday_date)
    if not candidates:
        return []
    blocks = User._blocked_users
    blocked_ids = set()
    for blocker_id, blocked_id in db.session.query(
        blocks.c.blocker_id, blocks.c.blocked_id
    ).filter(or_(blocks.c.blocker_id == member.id,
                 blocks.c.blocked_id == member.id)).all():
        blocked_ids.add(blocked_id if blocker_id == member.id else blocker_id)
    return [person for person in candidates
            if person.id != member.id and person.id not in blocked_ids]


def ensure_daily_birthday_notification(recipient, birthday_date, candidates=None,
                                       visible=None):
    """Keep one persistent birthday message for this recipient and local day."""
    from sqlalchemy.exc import IntegrityError
    from models import Notification
    from extensions import cache, socketio

    if not recipient.birthday_notifications_enabled:
        return None
    candidates = candidates if candidates is not None else birthday_people_on(birthday_date)
    visible = visible if visible is not None else eligible_birthday_people(
        recipient, birthday_date, candidates
    )
    own_birthday = any(person.id == recipient.id for person in candidates)
    if not visible and not own_birthday:
        return None
    count = len(visible)
    names = ", ".join(person.first_name for person in visible[:3])
    if count > 3:
        names += f" and {count - 3} more"
    summary = (f"{count} {'person has' if count == 1 else 'people have'} birthdays today"
               + (f": {names}." if names else "."))
    message = (
        f"Happy birthday, {recipient.first_name}!"
        + (f" {summary}" if visible else " Wishing you a wonderful day.")
        if own_birthday else summary
    )
    kind = "birthday_greeting" if own_birthday else "birthday_reminder"
    event_key = f"birthday:{birthday_date.isoformat()}"
    for attempt in range(2):
        try:
            notification = Notification.query.filter(
                Notification.user_id == recipient.id,
                Notification.entity_type == event_key,
                Notification.type.in_(("birthday_greeting", "birthday_reminder")),
            ).first()
            created = notification is None
            if created:
                notification = Notification(
                    user_id=recipient.id,
                    actor_id=recipient.id,
                    type=kind,
                    entity_id=recipient.id,
                    entity_type=event_key,
                    message=message,
                )
                db.session.add(notification)
                db.session.flush()
            else:
                notification.message = message
                notification.type = kind
                notification.actor_id = recipient.id
                notification.entity_id = recipient.id
            db.session.commit()
            if created:
                try:
                    cache.delete(f"notification_count_{recipient.id}")
                    unread = Notification.query.filter_by(
                        user_id=recipient.id, is_read=False
                    ).count()
                    socketio.emit(
                        "notification_count_update",
                        {"count": unread},
                        room=f"user_{recipient.id}",
                    )
                except Exception:
                    logger.exception(
                        "Birthday notification event failed for recipient %s; row was saved",
                        recipient.id,
                    )
            return notification
        except IntegrityError:
            db.session.rollback()
            if attempt:
                raise
    raise RuntimeError("Unable to save birthday notification")


def ensure_birthday_notification(recipient, birthday_user, birthday_date,
                                 candidates=None, daily_notification=None):
    """Keep widget state per birthday, linked to the daily notification."""
    from sqlalchemy.exc import IntegrityError

    for attempt in range(2):
        try:
            row = BirthdayNotification.query.filter_by(
                user_id=recipient.id, birthday_user_id=birthday_user.id,
                birthday_date=birthday_date,
            ).first()
            if row is None:
                row = BirthdayNotification(
                    user_id=recipient.id, birthday_user_id=birthday_user.id,
                    birthday_date=birthday_date, is_seen=False, is_wished=False,
                )
                db.session.add(row)
                db.session.flush()
            notification = daily_notification or ensure_daily_birthday_notification(
                recipient, birthday_date, candidates=candidates
            )
            if notification and row.notification_id != notification.id:
                row.notification_id = notification.id
                db.session.commit()
            return row, notification
        except IntegrityError:
            db.session.rollback()
            if attempt:
                raise
    raise RuntimeError("Unable to save birthday widget state")


def send_birthday_reminder_push(recipient, row, notification):
    """Send at most one push per recipient/day, retrying failures."""
    from models import PushSubscription
    from utils.push_service import send_push_notification

    if not notification or not recipient.birthday_notifications_enabled:
        return
    if BirthdayNotification.query.filter_by(
        user_id=recipient.id, birthday_date=row.birthday_date,
        notification_id=notification.id,
    ).filter(BirthdayNotification.push_sent_at.isnot(None)).first():
        return
    if not PushSubscription.query.filter_by(user_id=recipient.id).first():
        return
    try:
        sent = bool(send_push_notification(recipient.id, {
            "title": "Birthday reminder",
            "body": notification.message,
            "url": f"/notifications/{notification.id}/open",
            "notification_id": notification.id,
            "event_type": "birthday",
            "tag": f"birthday-{notification.id}",
        }))
    except Exception:
        db.session.rollback()
        logger.exception("Birthday push failed for recipient %s", recipient.id)
        return
    if sent:
        BirthdayNotification.query.filter_by(
            user_id=recipient.id, birthday_date=row.birthday_date,
            notification_id=notification.id,
        ).update({"push_sent_at": utcnow()}, synchronize_session=False)
        db.session.commit()
    else:
        logger.warning(
            "Birthday push will retry for recipient %s notification %s",
            recipient.id, notification.id,
        )


def process_birthday_push(user, year):
    """Attempt one user's annual birthday push and record completed outcomes."""
    with birthday_delivery_lock(user.id, year) as acquired:
        if not acquired:
            return "already_processing"
        return _process_birthday_push_locked(user, year)


@contextmanager
def birthday_delivery_lock(user_id, year):
    """Serialize one user/year delivery across dedicated PostgreSQL schedulers."""
    if db.engine.dialect.name != "postgresql":
        yield True
        return

    from sqlalchemy import text

    delivery_key = f"{user_id}:{year}"
    with db.engine.connect() as lock_conn:
        acquired = lock_conn.execute(
            text(
                "SELECT pg_try_advisory_lock("
                "hashtext('kimbela:birthday'), hashtext(:delivery_key))"
            ),
            {"delivery_key": delivery_key},
        ).scalar()
        try:
            yield bool(acquired)
        finally:
            if acquired:
                lock_conn.execute(
                    text(
                        "SELECT pg_advisory_unlock("
                        "hashtext('kimbela:birthday'), hashtext(:delivery_key))"
                    ),
                    {"delivery_key": delivery_key},
                )


def _process_birthday_push_locked(user, year):
    """Deliver birthday channels while a production advisory lock is held."""
    from models import BirthdayNotificationLog, PushSubscription
    from utils.push_service import send_push_notification

    if not user.dob or not user.birthday_notifications_enabled:
        return "not_due"
    birthday_date = observed_birthday_date(user.dob, year)
    birthday_row, notification = ensure_birthday_notification(
        user, user, birthday_date
    )

    existing_log = BirthdayNotificationLog.query.filter_by(
        user_id=user.id,
        year=year,
    ).first()
    if existing_log:
        return "already_completed"

    payload = {
        "title": "🎉 Happy Birthday!",
        "body": f"Wishing you a great day, {user.first_name or 'friend'}! 🎂",
        "icon": "/static/assets/img/kimbela_icon_512.png",
        "url": f"/notifications/{notification.id}/open",
        "notification_id": notification.id,
        "event_type": "birthday",
        "tag": f"birthday-{notification.id}",
    }

    push_state = "sent" if birthday_row.push_sent_at else "unavailable"
    has_push_subscription = (
        PushSubscription.query.filter_by(user_id=user.id).first() is not None
    )
    if has_push_subscription and not birthday_row.push_sent_at:
        try:
            push_succeeded = bool(send_push_notification(user.id, payload))
        except Exception:
            db.session.rollback()
            push_succeeded = False
            logger.exception("Birthday push raised unexpectedly for user %s", user.id)

        if push_succeeded:
            push_state = "sent"
            saved_row = db.session.get(BirthdayNotification, birthday_row.id)
            saved_row.push_sent_at = utcnow()
            db.session.commit()
        else:
            remaining_subscriptions = PushSubscription.query.filter_by(
                user_id=user.id
            ).count()
            if remaining_subscriptions:
                push_state = "retry"
                logger.warning(
                    "Birthday push failed transiently for user %s; leaving it "
                    "eligible for retry",
                    user.id,
                )

    email_succeeded = False
    try:
        from email_service import EmailService

        email_succeeded = bool(EmailService.send_birthday_email(user))
    except Exception:
        logger.exception("Birthday email raised unexpectedly for user %s", user.id)

    # Keep the annual completion retryable until all available channels finish.
    if not email_succeeded or push_state == "retry":
        logger.warning(
            "Birthday delivery incomplete for user %s: email_succeeded=%s "
            "push_state=%s",
            user.id,
            email_succeeded,
            push_state,
        )
        return "retry"

    db.session.add(BirthdayNotificationLog(
        user_id=user.id, year=year, notified_self=True,
    ))
    db.session.commit()
    return "completed"


def birthday_delivery_due(user, now_utc=None):
    """Return the user's local birthday year when the hourly delivery is due."""
    if not user or not user.is_active or not user.dob:
        return None

    import pytz

    now_utc = now_utc or datetime.now(pytz.utc)
    if now_utc.tzinfo is None:
        now_utc = pytz.utc.localize(now_utc)
    try:
        local_tz = pytz.timezone(user.timezone or "UTC")
    except (pytz.UnknownTimeZoneError, AttributeError):
        local_tz = pytz.UTC
    local_now = now_utc.astimezone(local_tz)
    if (
        local_now.date() == observed_birthday_date(user.dob, local_now.year)
        and local_now.hour >= 9
    ):
        return local_now.year
    return None


def process_due_birthday_delivery(user, now_utc=None):
    """Process a birthday only when the user's local delivery window is due."""
    delivery_year = birthday_delivery_due(user, now_utc=now_utc)
    if delivery_year is None:
        return "not_due"
    return process_birthday_push(user, delivery_year)


def _parse_bool_flag(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _parse_int_setting(value, default, *, minimum=1, maximum=None):
    if value in (None, ""):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed < minimum:
        return default
    if maximum is not None and parsed > maximum:
        return default
    return parsed


def get_video_cleanup_settings(app=None):
    """Return video expiration cleanup settings and allow an explicit opt-out."""
    import os

    cfg = getattr(app, "config", {}) or {}
    enabled_raw = cfg.get("ENABLE_VIDEO_EXPIRATION_CLEANUP")
    if enabled_raw is None:
        enabled_raw = os.getenv("ENABLE_VIDEO_EXPIRATION_CLEANUP")

    dry_run_raw = cfg.get("VIDEO_CLEANUP_DRY_RUN")
    if dry_run_raw is None:
        dry_run_raw = os.getenv("VIDEO_CLEANUP_DRY_RUN")

    days_raw = cfg.get("VIDEO_EXPIRATION_DAYS")
    if days_raw is None:
        days_raw = os.getenv("VIDEO_EXPIRATION_DAYS")

    batch_raw = cfg.get("VIDEO_CLEANUP_BATCH_SIZE")
    if batch_raw is None:
        batch_raw = os.getenv("VIDEO_CLEANUP_BATCH_SIZE")

    hour_raw = cfg.get("VIDEO_CLEANUP_CRON_HOUR")
    if hour_raw is None:
        hour_raw = os.getenv("VIDEO_CLEANUP_CRON_HOUR")

    minute_raw = cfg.get("VIDEO_CLEANUP_CRON_MINUTE")
    if minute_raw is None:
        minute_raw = os.getenv("VIDEO_CLEANUP_CRON_MINUTE")

    return {
        "enabled": _parse_bool_flag(enabled_raw, default=True),
        "dry_run": _parse_bool_flag(dry_run_raw, default=False),
        "expiration_days": _parse_int_setting(days_raw, 10, minimum=1),
        "batch_size": _parse_int_setting(batch_raw, 100, minimum=1),
        "cron_hour": _parse_int_setting(hour_raw, 3, minimum=0, maximum=23),
        "cron_minute": _parse_int_setting(minute_raw, 30, minimum=0, maximum=59),
    }


def init_scheduler(app):
    """Initialize the background scheduler with optimized settings"""
    global scheduler

    # Check if scheduler already running
    if scheduler and scheduler.running:
        logger.info("Scheduler already running")
        return scheduler

    # Create scheduler with optimized settings
    scheduler_timezone = get_localzone()
    scheduler = BackgroundScheduler(
        daemon=True,
        timezone=scheduler_timezone,
        job_defaults={
            "coalesce": True,  # Combine multiple pending jobs
            "max_instances": 3,  # Limit concurrent jobs
            "misfire_grace_time": 300,  # 5 minutes grace period
        },
    )

    @scheduler.scheduled_job(
        "date",
        id="ai_group_membership_sync",
        max_instances=1,
        coalesce=True,
    )
    def synchronize_ai_group_memberships():
        """Repair existing memberships once when the dedicated process starts."""
        with AI_MEMBERSHIP_ACTIVITY_LOCK:
            with app.app_context():
                try:
                    from utils.ai_group_membership import sync_ai_group_memberships

                    inserted = sync_ai_group_memberships()
                    db.session.commit()
                    logger.info(
                        "AI group membership sync inserted %s memberships", inserted
                    )
                except Exception as exc:
                    db.session.rollback()
                    logger.error("AI group membership sync failed: %s", exc)

    # AI persona activity remains in the one dedicated scheduler process. A
    # daily bounded pass gives each half-week slot retry opportunities after a
    # provider/configuration failure. Production also runs once at startup.
    ai_activity_schedule_options = {}
    if not app.config.get("TESTING"):
        # Let the one-time membership repair finish before the first activity
        # pass. The shared lock also serializes them if repair takes longer
        # than the delay. APScheduler requires an aware scheduler-local value;
        # time_utils.utcnow() is intentionally naive for database columns.
        ai_activity_schedule_options["next_run_time"] = ai_activity_startup_time(
            scheduler.timezone
        )

    @scheduler.scheduled_job(
        "interval",
        hours=AI_PERSONA_ACTIVITY_INTERVAL_HOURS,
        id="ai_persona_activity",
        max_instances=1,
        coalesce=True,
        **ai_activity_schedule_options,
    )
    def run_ai_persona_activity():
        """Run the bounded AI activity pass and retain due slots on failure."""
        with AI_MEMBERSHIP_ACTIVITY_LOCK:
            return run_ai_persona_activity_once(app)

    # Campaign expiry check - every 6 hours (was every hour)
    @scheduler.scheduled_job("interval", hours=6, id="campaign_expiry_check")
    def check_expired_campaigns():
        """Check for expired campaigns every 6 hours"""
        with app.app_context():
            start_time = time.time()
            try:
                # Import here to avoid circular imports
                from campaign_service import CampaignService

                campaign_service = CampaignService()

                # Batch process expired campaigns
                expired_count = campaign_service.check_campaign_expiry()

                # Check for campaigns expiring soon (7 days, not 3)
                expiring_soon = campaign_service.get_expiring_soon_campaigns(days=7)
                for campaign in expiring_soon[:50]:  # Limit to 50 per run
                    if not getattr(campaign, "expiry_notification_sent", False):
                        campaign_service.send_expiry_reminder(campaign)
                        campaign.expiry_notification_sent = True

                if expired_count > 0 or expiring_soon:
                    db.session.commit()

                elapsed = time.time() - start_time
                if elapsed > 5:  # Log if took more than 5 seconds
                    logger.warning(f"Campaign expiry check took {elapsed:.2f}s")

            except Exception as e:
                logger.error(f"Error in campaign expiry check: {str(e)}")
                db.session.rollback()

    # Daily maintenance - 2 AM (off-peak hours)
    @scheduler.scheduled_job("cron", hour=2, minute=0, id="daily_maintenance")
    def daily_maintenance():
        """Daily maintenance tasks during off-peak hours"""
        with app.app_context():
            start_time = time.time()
            try:
                # Only update campaigns with recent activity
                from models import AdCampaign

                # Limit to campaigns with activity in last 7 days
                seven_days_ago = utcnow() - timedelta(days=7)
                campaigns = (
                    AdCampaign.query.filter(
                        AdCampaign.impressions > 0,
                        AdCampaign.updated_at >= seven_days_ago,
                    )
                    .limit(100)
                    .all()
                )  # Limit to 100 campaigns

                for campaign in campaigns:
                    if campaign.impressions > 0:
                        campaign.click_through_rate = (
                            campaign.clicks / campaign.impressions
                        ) * 100

                # Update marketplace stats in bulk
                update_marketplace_stats_bulk()

                db.session.commit()

                elapsed = time.time() - start_time
                logger.info(f"Daily maintenance completed in {elapsed:.2f}s")

            except Exception as e:
                logger.error(f"Error in daily maintenance: {str(e)}")
                db.session.rollback()

    # Automated video expiration cleanup runs daily by default.
    video_cleanup_cfg = get_video_cleanup_settings(app)
    if video_cleanup_cfg["enabled"]:
        @scheduler.scheduled_job(
            "cron",
            hour=video_cleanup_cfg["cron_hour"],
            minute=video_cleanup_cfg["cron_minute"],
            id="video_expiration_cleanup",
        )
        def scheduled_video_expiration_cleanup():
            """Automatically expire and delete uploaded videos older than the retention window."""
            with app.app_context():
                current_cfg = get_video_cleanup_settings(app)
                if not current_cfg["enabled"]:
                    logger.info("Scheduled video expiration cleanup skipped: disabled by config")
                    return None
                start_time = time.time()
                try:
                    from utils.video_service import cleanup_expired_videos

                    result = cleanup_expired_videos(
                        cutoff_delta=timedelta(days=current_cfg["expiration_days"]),
                        batch_size=current_cfg["batch_size"],
                        dry_run=current_cfg["dry_run"],
                    )
                    elapsed = time.time() - start_time
                    logger.info(
                        "Video expiration cleanup finished in %.2fs: %s",
                        elapsed,
                        result,
                    )
                    return result
                except Exception as exc:
                    logger.error("Error in scheduled video expiration cleanup: %s", exc)
                    db.session.rollback()
                    return None
    else:
        logger.info(
            "Video expiration cleanup schedule is disabled "
            "(set ENABLE_VIDEO_EXPIRATION_CLEANUP=1 to enable)"
        )

    # Marketplace subscription check - 10 AM (once per day)
    @scheduler.scheduled_job("cron", hour=10, minute=0, id="marketplace_subscriptions")
    def check_marketplace_subscriptions():
        """Check marketplace subscriptions - optimized"""
        with app.app_context():
            start_time = time.time()
            try:
                # Run checks in sequence with limits
                check_expiring_subscriptions_optimized()
                check_expired_subscriptions_optimized()

                elapsed = time.time() - start_time
                logger.info(f"Marketplace check completed in {elapsed:.2f}s")

            except Exception as e:
                logger.error(f"Error in marketplace subscription check: {str(e)}")

    # Matchmaking expiry - 11 AM (once per day)
    @scheduler.scheduled_job("cron", hour=11, minute=0, id="matchmaking_expiry")
    def check_matchmaking_expiry():
        """Check matchmaking expiry - optimized"""
        with app.app_context():
            start_time = time.time()
            try:
                # Use batch processing
                check_expired_matchmaking_batch()

                elapsed = time.time() - start_time
                logger.info(f"Matchmaking check completed in {elapsed:.2f}s")

            except Exception as e:
                logger.error(f"Error in matchmaking expiry check: {str(e)}")

    # Inactive sellers check - Wednesdays at 10 AM (once per week)
    @scheduler.scheduled_job(
        "cron", day_of_week="wed", hour=10, minute=0, id="inactive_sellers"
    )
    def check_inactive_sellers():
        """Check inactive sellers - weekly instead of daily"""
        with app.app_context():
            start_time = time.time()
            try:
                check_inactive_sellers_optimized()

                elapsed = time.time() - start_time
                logger.info(f"Inactive sellers check completed in {elapsed:.2f}s")

            except Exception as e:
                logger.error(f"Error checking inactive sellers: {str(e)}")

    # Weekly report - Monday at 3 AM (off-peak)
    @scheduler.scheduled_job(
        "cron", day_of_week="mon", hour=3, minute=0, id="weekly_report"
    )
    def weekly_performance_report():
        """Weekly report - optimized"""
        with app.app_context():
            start_time = time.time()
            try:
                generate_marketplace_report_optimized()

                elapsed = time.time() - start_time
                logger.info(f"Weekly report completed in {elapsed:.2f}s")

            except Exception as e:
                logger.error(f"Error in weekly performance report: {str(e)}")

    # In-app birthday notifications and PWA reminders checked hourly.
    @scheduler.scheduled_job(
        "cron", minute=10, id="birthday_in_app_notifications"
    )
    def create_birthday_notifications():
        with app.app_context():
            try:
                check_and_create_birthday_notifications()
            except Exception:
                logger.exception("Error creating in-app birthday notifications")
                db.session.rollback()

    # Birthday Pushes - Hourly check (Step 5 & 6)
    @scheduler.scheduled_job("cron", minute=0, id="birthday_web_pushes")
    def send_birthday_pushes():
        """Hourly check to send birthday pushes to users in their local timezone"""
        with app.app_context():
            from models import User

            try:
                users = User.query.filter(
                    User.dob.isnot(None),
                    User.is_active.is_(True),
                ).all()
                for user in users:
                    try:
                        result = process_due_birthday_delivery(user)
                        if result == "completed":
                            time.sleep(0.5) # Prevent blasting the CPU/network
                    except Exception:
                        db.session.rollback()
                        logger.exception("Birthday delivery failed for user %s", user.id)
            except Exception:
                logger.exception("Error in send_birthday_pushes")
                db.session.rollback()

    # Start the scheduler
    scheduler.start()
    logger.info("Optimized scheduler started successfully")

    return scheduler


# ========== OPTIMIZED HELPER FUNCTIONS ==========


def check_expiring_subscriptions_optimized():
    """Optimized version - batch processing"""
    try:
        three_days_from_now = utcnow() + timedelta(days=3)
        now = utcnow()

        # Use direct SQL for efficiency
        from sqlalchemy import text

        # Find services expiring soon (limit 100)
        query = text(
            """
            SELECT DISTINCT ON (seller_id) 
                   id, seller_id, title, subscription_expires
            FROM marketplace_service 
            WHERE subscription_status = 'active'
              AND subscription_expires <= :expiry_date
              AND subscription_expires > :now
              AND status = 'active'
              AND (expiry_reminder_sent IS NULL OR expiry_reminder_sent = false)
            ORDER BY seller_id, subscription_expires ASC
            LIMIT 100
        """
        )

        result = db.session.execute(
            query, {"expiry_date": three_days_from_now, "now": now}
        ).fetchall()

        if result:
            from models import User, MarketplaceService

            seller_ids = [row[1] for row in result]

            # Fetch sellers in bulk
            sellers = User.query.filter(User.id.in_(seller_ids)).all()
            seller_dict = {seller.id: seller for seller in sellers}

            for row in result:
                seller = seller_dict.get(row[1])
                if seller:
                    service = MarketplaceService.query.get(row[0])
                    if service:
                        # Send reminder
                        send_subscription_reminder_optimized(
                            seller, "expiring_soon", service
                        )
                        service.expiry_reminder_sent = True

            db.session.commit()
            logger.info(f"Processed {len(result)} expiring subscriptions")

    except Exception as e:
        logger.error(f"Error checking expiring subscriptions: {str(e)}")
        db.session.rollback()


def check_expired_subscriptions_optimized():
    """Optimized version with batch update"""
    try:
        now = utcnow()

        # Update expired subscriptions in bulk
        from models import MarketplaceService

        expired_count = (
            db.session.query(MarketplaceService)
            .filter(
                MarketplaceService.subscription_status == "active",
                MarketplaceService.subscription_expires <= now,
                MarketplaceService.status == "active",
            )
            .update(
                {MarketplaceService.subscription_status: "expired"},
                synchronize_session=False,
            )
        )

        if expired_count > 0:
            db.session.commit()
            logger.info(f"Updated {expired_count} expired subscriptions")

            # Send notifications in background (optional)
            # Can be done async via task queue

    except Exception as e:
        logger.error(f"Error checking expired subscriptions: {str(e)}")
        db.session.rollback()


def check_expired_matchmaking_batch():
    """Batch process expired matchmaking requests"""
    try:
        from models import MatchmakingRequest

        now = utcnow()

        # Update in bulk
        expired_count = (
            db.session.query(MatchmakingRequest)
            .filter(
                MatchmakingRequest.status == "active",
                MatchmakingRequest.end_date <= now,
                MatchmakingRequest.payment_status == "paid",
            )
            .update(
                {
                    MatchmakingRequest.status: "expired",
                    MatchmakingRequest.updated_at: now,
                },
                synchronize_session=False,
            )
        )

        if expired_count > 0:
            db.session.commit()
            logger.info(f"Marked {expired_count} matchmaking requests as expired")

    except Exception as e:
        logger.error(f"Error checking expired matchmaking requests: {str(e)}")
        db.session.rollback()


def check_inactive_sellers_optimized():
    """Optimized check for inactive sellers"""
    try:
        from models import User, MarketplaceService

        # Find sellers with services but no active subscription
        # Using subquery for efficiency
        subquery = (
            db.session.query(MarketplaceService.seller_id)
            .filter(
                MarketplaceService.status == "active",
                MarketplaceService.subscription_status == "active",
                MarketplaceService.subscription_expires > utcnow(),
            )
            .distinct()
            .subquery()
        )

        # Get sellers not in the active subscription list
        sellers = (
            User.query.filter(
                User.marketplace_services.any(MarketplaceService.status == "active")
            )
            .filter(~User.id.in_(db.session.query(subquery.c.seller_id)))
            .limit(50)
            .all()
        )  # Limit to 50 per run

        # Send promotions in batch (optional)
        # Could be moved to task queue

        logger.info(f"Found {len(sellers)} sellers without active subscription")

    except Exception as e:
        logger.error(f"Error checking inactive sellers: {str(e)}")


def update_marketplace_stats_bulk():
    """Bulk update marketplace statistics"""
    try:
        from sqlalchemy import text

        # Use SQL for bulk update
        update_query = text(
            """
            UPDATE marketplace_service 
            SET ranking_score = (
                (views * 0.1) + 
                (clicks * 0.5) + 
                (COALESCE(average_rating, 0) * 20)
            ) * CASE 
                WHEN subscription_status = 'active' 
                     AND subscription_expires > CURRENT_TIMESTAMP 
                THEN 3 
                ELSE 1 
            END
            WHERE status = 'active'
              AND updated_at >= CURRENT_TIMESTAMP - INTERVAL '7 days'
            LIMIT 200
        """
        )

        db.session.execute(update_query)
        logger.info("Updated marketplace stats in bulk")

    except Exception as e:
        logger.error(f"Error updating marketplace stats: {str(e)}")


def generate_marketplace_report_optimized():
    """Optimized weekly report"""
    try:
        from sqlalchemy import func

        week_ago = utcnow() - timedelta(days=7)

        # Single query for all stats
        stats = (
            db.session.query(
                func.count(MarketplaceService.id).label("total_services"),
                func.sum(MarketplaceService.views).label("total_views"),
                func.sum(
                    func.case((MarketplaceService.created_at >= week_ago, 1), else_=0)
                ).label("new_services"),
                func.sum(
                    func.case(
                        (MarketplaceService.subscription_status == "active", 1), else_=0
                    )
                ).label("subscribed_services"),
            )
            .filter(MarketplaceService.status == "active")
            .first()
        )

        if stats:
            total_services = stats.total_services or 0
            subscribed_services = stats.subscribed_services or 0
            subscription_rate = (
                (subscribed_services / total_services * 100)
                if total_services > 0
                else 0
            )

            logger.info(
                f"""
            Weekly Marketplace Report:
            - Total Active Services: {total_services}
            - New Services (7 days): {stats.new_services or 0}
            - Subscribed Services: {subscribed_services}
            - Total Views: {stats.total_views or 0}
            - Subscription Rate: {subscription_rate:.1f}%
            """
            )

    except Exception as e:
        logger.error(f"Error generating marketplace report: {str(e)}")


def send_subscription_reminder_optimized(user, reminder_type, service=None):
    """Optimized email sending with template caching"""
    try:
        # Import here to avoid circular imports
        from extensions import mail
        from resend_mail import Message

        # Use template caching
        templates = {
            "expiring_soon": {
                "subject": f"⏰ Your Kimbela Subscription Expires Soon!",
                "template": "email/expiring_soon.html",
            },
            "expired": {
                "subject": f"📉 Your Kimbela Subscription Has Expired",
                "template": "email/expired.html",
            },
            "welcome": {
                "subject": f"🎉 Welcome to Kimbela Marketplace!",
                "template": "email/welcome.html",
            },
        }

        if reminder_type not in templates:
            return

        template_info = templates[reminder_type]

        # Create message - actual email sending could be moved to task queue
        msg = Message(
            subject=template_info["subject"],
            recipients=[user.email],
            sender=current_app.config["MAIL_DEFAULT_SENDER"],
        )

        # For now, just log it (to avoid email spam during debugging)
        logger.info(f"Would send {reminder_type} email to {user.email}")

        # Uncomment to actually send emails:
        # msg.html = render_email_template(template_info["template"], user=user, service=service)
        # mail.send(msg)

    except Exception as e:
        logger.error(f"Error preparing {reminder_type} email: {str(e)}")


# ========== MANUAL TRIGGERS (FOR TESTING) ==========


def manual_trigger_all_checks():
    """Manually trigger all checks for testing"""
    try:
        from flask import current_app

        with current_app.app_context():
            logger.info("Starting manual trigger of all checks...")

            check_expired_campaigns()
            daily_maintenance()
            check_marketplace_subscriptions()
            check_matchmaking_expiry()
            check_inactive_sellers()
            weekly_performance_report()

            logger.info("Manual trigger completed")
            return True

    except Exception as e:
        logger.error(f"Error in manual trigger: {str(e)}")
        return False


def get_scheduler_status():
    """Get scheduler status"""
    global scheduler
    if scheduler:
        jobs = scheduler.get_jobs()
        return {
            "running": scheduler.running,
            "job_count": len(jobs),
            "jobs": [
                {"id": job.id, "next_run": str(job.next_run_time)} for job in jobs
            ],
        }
    return {"running": False, "job_count": 0, "jobs": []}


def pause_scheduler():
    """Pause scheduler"""
    global scheduler
    if scheduler and scheduler.running:
        scheduler.pause()
        logger.info("Scheduler paused")
        return True
    return False


# Add this to your existing scheduler.py (at the end, before the last line)


def manual_trigger_matchmaking_expiry_check():
    """Manually trigger matchmaking expiry check (for testing)"""
    try:
        from flask import current_app

        with current_app.app_context():
            # Import EmailService inside the function to avoid circular imports
            from email_service import EmailService

            success = EmailService.check_and_send_expiry_reminders()
            logger.info(
                f"Manual matchmaking expiry check: {'Success' if success else 'Failed'}"
            )
            return success
    except Exception as e:
        logger.error(f"Error in manual matchmaking expiry check: {str(e)}")
        return False


def manual_trigger_video_cleanup(
    app=None,
    *,
    dry_run=False,
    batch_size=100,
    expiration_days=None,
):
    """Manually trigger video expiration cleanup (for admin or testing)."""
    target_app = app or current_app
    with target_app.app_context():
        from utils.video_service import DEFAULT_EXPIRATION_DAYS, cleanup_expired_videos

        days = expiration_days if expiration_days is not None else DEFAULT_EXPIRATION_DAYS
        return cleanup_expired_videos(
            cutoff_delta=timedelta(days=days),
            batch_size=batch_size,
            dry_run=dry_run,
        )


def manual_backfill_legacy_video_timestamps(
    app=None,
    *,
    dry_run=True,
    batch_size=100,
    stamp_missing_with_now=False,
):
    """Explicit operator entrypoint to backfill NULL video_uploaded_at from file mtime."""
    target_app = app or current_app
    with target_app.app_context():
        from utils.video_service import backfill_legacy_video_timestamps

        return backfill_legacy_video_timestamps(
            dry_run=dry_run,
            batch_size=batch_size,
            stamp_missing_with_now=stamp_missing_with_now,
        )


def resume_scheduler():
    """Resume scheduler"""
    global scheduler
    if scheduler:
        scheduler.resume()
        logger.info("Scheduler resumed")
        return True
    return False


def check_and_create_birthday_notifications(now_utc=None, *, send_push=True):
    """Create local-day birthday digests; optionally deliver reminder pushes."""
    import pytz

    now = now_utc or datetime.now(pytz.UTC)
    if now.tzinfo is None:
        now = pytz.UTC.localize(now)
    birthdays_by_day = {}
    for member in User.query.filter(User.is_active.is_(True)).all():
        try:
            try:
                local_zone = pytz.timezone(member.timezone or "UTC")
            except (pytz.UnknownTimeZoneError, AttributeError):
                local_zone = pytz.UTC
            local_now = now.astimezone(local_zone)
            if local_now.hour < 9:
                continue
            today = local_now.date()
            if today not in birthdays_by_day:
                birthdays_by_day[today] = birthday_people_on(today)
            candidates = birthdays_by_day[today]
            if not member.birthday_notifications_enabled:
                continue
            visible = eligible_birthday_people(member, today, candidates)
            own_birthday = any(person.id == member.id for person in candidates)
            if not visible and not own_birthday:
                continue
            notification = ensure_daily_birthday_notification(
                member, today, candidates, visible=visible
            )
            row_for_push = None
            if own_birthday:
                row_for_push, _ = ensure_birthday_notification(
                    member, member, today, candidates, daily_notification=notification
                )
            for person in visible:
                row, _ = ensure_birthday_notification(
                    member, person, today, candidates, daily_notification=notification
                )
                if row_for_push is None:
                    row_for_push = row
            if send_push:
                send_birthday_reminder_push(member, row_for_push, notification)
        except Exception:
            db.session.rollback()
            logger.exception("Birthday reminder processing failed for recipient %s", member.id)


def init_preview_notification_scheduler(app):
    """Start only the in-app birthday job in an explicitly enabled preview process."""
    global preview_notification_scheduler

    if os.environ.get("KIMBELA_PREVIEW") != "1":
        raise RuntimeError("Preview birthday scheduler requires KIMBELA_PREVIEW=1")
    with preview_notification_scheduler_lock:
        if scheduler and scheduler.running:
            raise RuntimeError("Preview birthday scheduler cannot share a production scheduler process")
        if preview_notification_scheduler and preview_notification_scheduler.running:
            return preview_notification_scheduler

        preview_notification_scheduler = BackgroundScheduler(
            daemon=True,
            timezone=get_localzone(),
            job_defaults={
                "coalesce": True,
                "max_instances": 1,
                "misfire_grace_time": 300,
            },
        )

        @preview_notification_scheduler.scheduled_job(
            "cron", minute=10, id="preview_birthday_in_app_notifications"
        )
        def create_preview_birthday_notifications():
            with app.app_context():
                try:
                    check_and_create_birthday_notifications(send_push=False)
                except Exception:
                    db.session.rollback()
                    logger.exception("Error creating preview in-app birthday notifications")

        preview_notification_scheduler.start()
        logger.info("Preview in-app birthday notification scheduler started")
        return preview_notification_scheduler

def _install_shutdown_signal_handlers(stop_event):
    """Install process signal handlers and return the previous handlers."""
    previous_handlers = {}

    def request_shutdown(signum, _frame):
        logger.info("Scheduler shutdown requested by signal %s", signum)
        stop_event.set()

    for signum in (signal.SIGTERM, signal.SIGINT):
        previous_handlers[signum] = signal.getsignal(signum)
        signal.signal(signum, request_shutdown)

    return previous_handlers


def _restore_signal_handlers(previous_handlers):
    for signum, handler in previous_handlers.items():
        signal.signal(signum, handler)


def run_scheduler_process(app, stop_event=None, scheduler_initializer=init_scheduler):
    """Start one scheduler instance, wait for shutdown, and stop it cleanly."""
    stop_event = stop_event or threading.Event()
    previous_handlers = _install_shutdown_signal_handlers(stop_event)
    scheduler_instance = None

    try:
        with app.app_context():
            scheduler_instance = scheduler_initializer(app)

        logger.info("Kimbela scheduler process is running")
        stop_event.wait()
    finally:
        if scheduler_instance is not None and scheduler_instance.running:
            scheduler_instance.shutdown(wait=True)
            logger.info("Kimbela scheduler stopped cleanly")
        _restore_signal_handlers(previous_handlers)


def main():
    """Executable entry point used by kimbela-scheduler.service."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # app_config.app is created by the existing create_app() application factory.
    from app_config import app

    run_scheduler_process(app)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
