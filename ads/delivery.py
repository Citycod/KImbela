"""The single paid-campaign eligibility and weighted selection service."""
import math
import random
import json
import os
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import and_, or_
from sqlalchemy.orm import joinedload

from extensions import db
from models import AdCampaign, SponsoredAd, User
from ads.security import safe_destination_url, safe_media_url
from payments.preview_free_mode import preview_free_mode


def _age(viewer, now):
    if not viewer or not viewer.dob:
        return None
    return now.year - viewer.dob.year - ((now.month, now.day) < (viewer.dob.month, viewer.dob.day))


def _target_values(value):
    """Normalize stored scalar/JSON targeting; empty and `all` mean unrestricted."""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return []
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            pass
    values = value if isinstance(value, (list, tuple, set)) else [value]
    if any(
        item is not None and str(item).strip().strip('"\'').casefold() == "all"
        for item in values
    ):
        return []
    return [
        item for item in values
        if item is not None and str(item).strip()
        and str(item).strip().strip('"\'').casefold() != "all"
    ]


def _matches(ad, viewer, now, blocked_advertisers=None):
    if not viewer:
        return False
    if getattr(viewer, "is_ai_persona", False):
        return False
    if blocked_advertisers is not None:
        if ad.user_id in blocked_advertisers:
            return False
    else:
        try:
            if ad.user and (viewer.is_blocked_by(ad.user) or ad.user.is_blocked_by(viewer)): return False
        except (AttributeError, TypeError):
            pass
    if (
        ad.user_id == viewer.id
        or getattr(viewer, "is_admin", False)
        or getattr(viewer, "is_super_admin", False)
    ):
        return True
    age = _age(viewer, now)
    for field, actual in (("target_gender", viewer.gender), ("target_country", viewer.country), ("target_state", viewer.state), ("target_city", viewer.city)):
        value = getattr(ad, field, None)
        choices = _target_values(value)
        if choices:
            if not actual or actual.casefold() not in {str(choice).casefold() for choice in choices}:
                return False
    countries = _target_values(ad.target_countries)
    if countries:
        if not viewer.country or viewer.country.casefold() not in {str(c).casefold() for c in countries}:
            return False
    for target_field, viewer_field in (
        ("target_interests", "interests"),
        ("target_education", "educational_level"),
        ("target_occupation", "occupation"),
        ("target_relationship", "marital_status"),
    ):
        raw_target = getattr(ad, target_field, None)
        target_values = _target_values(raw_target)
        if not target_values:
            continue
        viewer_value = getattr(viewer, viewer_field, None)
        if viewer_field == "interests":
            try:
                viewer_values = json.loads(viewer_value or "[]")
            except (ValueError, TypeError):
                viewer_values = [viewer_value] if viewer_value else []
            if not isinstance(viewer_values, list):
                viewer_values = [viewer_values]
            actual_values = {str(value).casefold() for value in viewer_values}
            if not actual_values.intersection(str(value).casefold() for value in target_values):
                return False
        elif not viewer_value or str(viewer_value).casefold() not in {str(value).casefold() for value in target_values}:
            return False
    if ad.target_age_min and (age is None or age < ad.target_age_min): return False
    if ad.target_age_max and (age is None or age > ad.target_age_max): return False
    return True


def eligible_campaigns(viewer, placements, now):
    if not viewer or not getattr(viewer, "is_authenticated", False): return []
    placements = set(placements or [])
    if not placements: return []
    placement_filter = AdCampaign.placement.in_(placements)
    if "sponsored" in placements:
        placement_filter = or_(placement_filter, AdCampaign.placement.is_(None))
    query = AdCampaign.query.filter(
        AdCampaign.status == "active",
        AdCampaign.payment_status.in_(["paid", "preview_free"] if preview_free_mode() else ["paid"]),
        AdCampaign.start_date <= now, AdCampaign.end_date > now,
        placement_filter,
    ).options(joinedload(AdCampaign.user)).order_by(AdCampaign.id.asc())
    ads = query.all()
    if not ads:
        return []
    advertiser_ids = {ad.user_id for ad in ads}
    blocks = User._blocked_users
    blocked_rows = db.session.query(blocks.c.blocker_id, blocks.c.blocked_id).filter(
        or_(
            and_(blocks.c.blocker_id == viewer.id, blocks.c.blocked_id.in_(advertiser_ids)),
            and_(blocks.c.blocked_id == viewer.id, blocks.c.blocker_id.in_(advertiser_ids)),
        )
    ).all() if advertiser_ids else []
    blocked_advertisers = set()
    for blocker_id, blocked_id in blocked_rows:
        blocked_advertisers.add(blocked_id if blocker_id == viewer.id else blocker_id)
    ads = [ad for ad in ads if _matches(ad, viewer, now, blocked_advertisers)]
    if not ads:
        return []

    from models import AdEvent

    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    campaign_ids = [ad.id for ad in ads]
    counts = dict(
        db.session.query(AdEvent.campaign_id, db.func.count(AdEvent.id))
        .filter(
            AdEvent.event_type == "impression",
            AdEvent.time_bucket >= day_start,
            AdEvent.time_bucket < day_end,
            AdEvent.campaign_id.in_(campaign_ids),
        )
        .group_by(AdEvent.campaign_id)
        .all()
    )
    user_counts = dict(
        db.session.query(AdEvent.campaign_id, db.func.count(AdEvent.id))
        .filter(
            AdEvent.user_id == viewer.id,
            AdEvent.event_type == "impression",
            AdEvent.time_bucket >= day_start,
            AdEvent.time_bucket < day_end,
            AdEvent.campaign_id.in_(campaign_ids),
        )
        .group_by(AdEvent.campaign_id)
        .all()
    )
    try:
        cap = max(1, int(os.getenv("AD_DAILY_FREQUENCY_CAP", "3")))
    except (TypeError, ValueError):
        cap = 3
    views_per_usd = configured_views_per_usd()
    eligible = []
    for ad in ads:
        if user_counts.get(ad.id, 0) >= cap:
            continue
        purchased = purchased_view_limit(ad, views_per_usd)
        if purchased is not None:
            remaining = purchased - max(0, int(ad.impressions or 0))
            if remaining <= 0:
                continue
            seconds_left = max(0, (ad.end_date - now).total_seconds())
            days_left = max(1, math.ceil(seconds_left / 86400))
            daily_target = math.ceil((remaining + counts.get(ad.id, 0)) / days_left)
            if counts.get(ad.id, 0) >= daily_target:
                continue
        eligible.append(ad)
    ads = eligible
    return ads


def configured_views_per_usd():
    """Return the optional fixed view allowance, or None when pacing is off."""
    raw_value = os.getenv("AD_VIEWS_PER_USD")
    if not raw_value:
        return None
    try:
        value = Decimal(raw_value)
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value


def purchased_view_limit(campaign, views_per_usd=None):
    if views_per_usd is None:
        views_per_usd = configured_views_per_usd()
    if views_per_usd is None or campaign.impressions_purchased is None:
        return None
    return max(0, int(campaign.impressions_purchased))


def pick(candidates, n, weight=lambda campaign: campaign.daily_budget):
    ranked = []
    for candidate in candidates:
        try: value = float(weight(candidate))
        except (TypeError, ValueError): value = 0
        if math.isfinite(value) and value > 0:
            ranked.append((random.random() ** (1 / value), candidate))
    ranked.sort(key=lambda row: row[0], reverse=True)
    return [candidate for _, candidate in ranked[:max(0, n)]]


def feed_candidates(viewer, now):
    """Paid feed campaigns first; use admin and house art only when none qualify."""
    paid = pick(eligible_campaigns(viewer, ["sponsored"], now), 1000)
    if paid:
        return [{
            "kind": "campaign", "id": f"ad_{ad.id}", "raw_id": ad.id,
            "item_type": "campaign", "title": ad.title,
            "description": ad.description, "badge": "Sponsored",
            "sponsor_name": ad.user.full_name if ad.user else "Sponsored Partner",
            "call_to_action": ad.call_to_action or "Learn More", "is_boost": False,
            "image_url": safe_media_url(ad.image),
            "target_url": safe_destination_url(ad.target_url),
            "placement": "sponsored",
        } for ad in paid]
    admin_ads = SponsoredAd.query.filter(
        SponsoredAd.status == "active",
        SponsoredAd.start_date <= now,
        SponsoredAd.end_date > now,
    ).order_by(SponsoredAd.id).all()
    candidates = [{
        "kind": "admin", "id": f"admin_{ad.id}", "raw_id": ad.id,
        "item_type": "admin", "title": ad.title, "description": ad.description,
        "badge": "Sponsored", "sponsor_name": "Kimbela Partner",
        "call_to_action": None, "is_boost": False,
        "image_url": safe_media_url(ad.image), "target_url": None,
        "placement": "sponsored",
    } for ad in admin_ads if safe_media_url(ad.image)]
    candidates.extend([
        {"kind": "house", "id": f"house_{index}", "raw_id": index,
         "item_type": "house", "title": "Kimbela community",
         "description": None, "badge": "Sponsored", "sponsor_name": "Kimbela",
         "call_to_action": None, "is_boost": False,
         "image_url": f"/static/assets/img/{filename}", "target_url": None,
         "placement": "sponsored"}
        for index, filename in enumerate(("banner-feed-scroll.jpeg", "banner-feed-connections.jpeg"), 1)
    ])
    return candidates


def group_feed_cadence():
    def positive(name, default):
        try:
            return max(1, int(os.getenv(name, str(default))))
        except (TypeError, ValueError):
            return default
    return positive("GROUP_AD_FIRST_AFTER", 5), positive("GROUP_AD_EVERY", 10)
