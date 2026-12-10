"""The single paid-campaign eligibility and weighted selection service."""
import math
import random

from sqlalchemy import or_

from extensions import db
from models import AdCampaign


def _age(viewer, now):
    if not viewer or not viewer.dob:
        return None
    return now.year - viewer.dob.year - ((now.month, now.day) < (viewer.dob.month, viewer.dob.day))


def _matches(ad, viewer, now):
    if not viewer:
        return False
    age = _age(viewer, now)
    for field, actual in (("target_gender", viewer.gender), ("target_country", viewer.country), ("target_state", viewer.state), ("target_city", viewer.city)):
        value = getattr(ad, field, None)
        if value:
            choices = value
            if field == "target_gender":
                import json
                try: choices = json.loads(value)
                except (ValueError, TypeError): choices = [value]
            choices = choices if isinstance(choices, list) else [choices]
            if not actual or actual.casefold() not in {str(choice).casefold() for choice in choices}:
                return False
    if ad.target_countries:
        import json
        try: countries = json.loads(ad.target_countries)
        except (ValueError, TypeError): countries = []
        if not viewer.country or viewer.country.casefold() not in {str(c).casefold() for c in countries}:
            return False
    if ad.target_age_min and (age is None or age < ad.target_age_min): return False
    if ad.target_age_max and (age is None or age > ad.target_age_max): return False
    if ad.user_id == viewer.id: return False
    try:
        if ad.user and (viewer.is_blocked_by(ad.user) or ad.user.is_blocked_by(viewer)): return False
    except (AttributeError, TypeError):
        pass
    if getattr(viewer, "is_admin", False) or getattr(viewer, "is_ai_persona", False): return False
    return True


def eligible_campaigns(viewer, placements, now):
    if not viewer or not getattr(viewer, "is_authenticated", False): return []
    placements = set(placements or [])
    if not placements: return []
    query = AdCampaign.query.filter(
        AdCampaign.status == "active", AdCampaign.payment_status == "paid",
        AdCampaign.start_date <= now, AdCampaign.end_date > now,
        AdCampaign.placement.in_(placements),
    ).order_by(AdCampaign.id.asc())
    ads = query.all()
    ads = [ad for ad in ads if _matches(ad, viewer, now)]
    try:
        from models import AdEvent
        cap = max(1, int(__import__("os").getenv("AD_DAILY_FREQUENCY_CAP", "3")))
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        counts = dict(db.session.query(AdEvent.campaign_id, db.func.count(AdEvent.id))
                      .filter(AdEvent.user_id == viewer.id, AdEvent.event_type == "impression",
                              AdEvent.time_bucket >= day_start, AdEvent.campaign_id.in_([a.id for a in ads]))
                      .group_by(AdEvent.campaign_id).all()) if ads else {}
        ads = [ad for ad in ads if counts.get(ad.id, 0) < cap]
    except Exception:
        db.session.rollback()
    price = __import__("os").getenv("AD_PRICE_PER_1000_NGN")
    if price:
        ads = [ad for ad in ads if not ad.impressions_purchased or ad.impressions < ad.impressions_purchased]
    return ads


def pick(candidates, n, weight=lambda campaign: campaign.daily_budget):
    ranked = []
    for candidate in candidates:
        try: value = float(weight(candidate))
        except (TypeError, ValueError): value = 0
        if math.isfinite(value) and value > 0:
            ranked.append((random.random() ** (1 / value), candidate))
    ranked.sort(key=lambda row: row[0], reverse=True)
    return [candidate for _, candidate in ranked[:max(0, n)]]
