"""Count admin and house feed banner events without duplicating time buckets."""
from sqlalchemy import update, func
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import FeedPromotionEvent, SponsoredAd
from time_utils import utcnow
from .tracking import _bucket_for


HOUSE_BANNERS = {1: "banner-feed-scroll.jpeg", 2: "banner-feed-connections.jpeg"}


def record_feed_promotion_event(ad_kind, ad_id, viewer, event_type, now=None):
    if ad_kind not in {"admin", "house"} or event_type not in {"impression", "click"}:
        return False
    if (
        not viewer
        or not getattr(viewer, "is_authenticated", False)
        or getattr(viewer, "is_ai_persona", False)
        or getattr(viewer, "is_admin", False)
        or getattr(viewer, "is_super_admin", False)
    ):
        return False
    now = now or utcnow()
    if ad_kind == "admin":
        ad = SponsoredAd.query.filter_by(id=ad_id, status="active").first()
        if ad is None or ad.start_date > now or ad.end_date <= now:
            return False
    elif ad_id not in HOUSE_BANNERS:
        return False

    db.session.add(FeedPromotionEvent(
        ad_kind=ad_kind, ad_id=ad_id, user_id=viewer.id,
        event_type=event_type, time_bucket=_bucket_for(event_type, now), created_at=now,
    ))
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        return False
    if ad_kind == "admin":
        column = SponsoredAd.impressions if event_type == "impression" else SponsoredAd.clicks
        db.session.execute(update(SponsoredAd).where(SponsoredAd.id == ad_id).values({column: func.coalesce(column, 0) + 1}))
    db.session.commit()
    return True
