"""Deduplicated, transaction-safe ad event recording."""
from datetime import timedelta
import math
import os
from sqlalchemy import case, func, update
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import AdCampaign, AdEvent
from .delivery import _matches, configured_views_per_usd, purchased_view_limit
from payments.preview_free_mode import preview_free_mode
from time_utils import utcnow


def _bucket_for(event_type, now):
    if event_type == "impression":
        return now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0)
    return now.replace(second=0, microsecond=0)


def _daily_event_count(campaign_id, now, user_id=None):
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    query = db.session.query(func.count(AdEvent.id)).filter(
        AdEvent.campaign_id == campaign_id,
        AdEvent.event_type == "impression",
        AdEvent.time_bucket >= start,
        AdEvent.time_bucket < end,
    )
    if user_id is not None:
        query = query.filter(AdEvent.user_id == user_id)
    return int(query.scalar() or 0)


def _within_pacing(campaign, now):
    limit = purchased_view_limit(campaign)
    if limit is None:
        return True
    remaining = limit - max(0, int(campaign.impressions or 0))
    if remaining <= 0:
        return False
    days_left = max(1, math.ceil(max(0, (campaign.end_date - now).total_seconds()) / 86400))
    daily_count = _daily_event_count(campaign.id, now)
    daily_target = math.ceil((remaining + daily_count) / days_left)
    return daily_count < daily_target


def _event_insert(event):
    values = {
        "campaign_id": event.campaign_id,
        "user_id": event.user_id,
        "event_type": event.event_type,
        "placement": event.placement,
        "time_bucket": event.time_bucket,
        "created_at": event.created_at,
    }
    dialect = db.session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert

        statement = insert(AdEvent).values(**values).on_conflict_do_nothing(
            constraint="uq_ad_event_bucket"
        )
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert

        statement = insert(AdEvent).values(**values).on_conflict_do_nothing(
            index_elements=[
                AdEvent.campaign_id,
                AdEvent.user_id,
                AdEvent.event_type,
                AdEvent.placement,
                AdEvent.time_bucket,
            ]
        )
    else:
        db.session.add(event)
        try:
            db.session.flush()
            return True
        except IntegrityError:
            db.session.rollback()
            return False
    return db.session.execute(statement).rowcount == 1


def record_ad_event(campaign_id, viewer, event_type, now=None):
    """Record one eligible impression or click. Duplicate time buckets are no-ops."""
    now = now or utcnow()
    if (
        event_type not in {"impression", "click"}
        or not viewer
        or not getattr(viewer, "is_authenticated", False)
    ):
        return False

    try:
        campaign = (
            AdCampaign.query.filter_by(id=campaign_id)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if (
            campaign is None
            or campaign.status != "active"
            or (campaign.payment_status != "paid" and not (campaign.payment_status == "preview_free" and preview_free_mode()))
            or campaign.start_date is None
            or campaign.end_date is None
            or campaign.start_date > now
            or campaign.end_date <= now
            or not _matches(campaign, viewer, now)
        ):
            db.session.rollback()
            return False

        # Owners and staff may inspect live creative without consuming paid delivery.
        if (
            campaign.user_id == viewer.id
            or getattr(viewer, "is_admin", False)
            or getattr(viewer, "is_super_admin", False)
        ):
            db.session.rollback()
            return False

        views_per_usd = configured_views_per_usd()
        view_limit = purchased_view_limit(campaign, views_per_usd)
        if (
            views_per_usd is not None
            and view_limit is not None
            and max(0, int(campaign.impressions or 0)) >= view_limit
        ):
            db.session.rollback()
            return False

        if event_type == "impression":
            try:
                cap = max(1, int(os.getenv("AD_DAILY_FREQUENCY_CAP", "3")))
            except (TypeError, ValueError):
                cap = 3
            if _daily_event_count(campaign.id, now, viewer.id) >= cap or not _within_pacing(campaign, now):
                db.session.rollback()
                return False

        event = AdEvent(
            campaign_id=campaign.id,
            user_id=viewer.id,
            event_type=event_type,
            placement=campaign.placement or "sponsored",
            time_bucket=_bucket_for(event_type, now),
            created_at=now,
        )
        if not _event_insert(event):
            db.session.rollback()
            return False

        if event_type == "impression":
            statement = update(AdCampaign).where(AdCampaign.id == campaign.id).values(
                impressions=func.coalesce(AdCampaign.impressions, 0) + 1
            )
        else:
            next_clicks = func.coalesce(AdCampaign.clicks, 0) + 1
            next_impressions = func.coalesce(AdCampaign.impressions, 0)
            statement = update(AdCampaign).where(AdCampaign.id == campaign.id).values(
                clicks=next_clicks,
                click_through_rate=case(
                    (next_impressions > 0, next_clicks * 100.0 / next_impressions),
                    else_=0.0,
                ),
            )
        db.session.execute(statement)
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        raise
