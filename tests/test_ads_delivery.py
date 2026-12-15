from datetime import date, timedelta
from types import SimpleNamespace
import uuid

from ads.delivery import eligible_campaigns, pick
from models import AdCampaign, User
from time_utils import utcnow


def _viewer(db, owner):
    viewer = User(
        first_name="Viewer",
        last_name="For Ads",
        email=f"ads-delivery-viewer-{uuid.uuid4().hex}@example.test",
        password_hash="test-only",
        phone_number=f"+234{uuid.uuid4().int % 10**10:010d}",
        dob=date(1990, 1, 1),
        gender="Male",
        city="Lagos",
        state="Lagos",
        country="Nigeria",
        marital_status="Single",
        is_active=True,
    )
    db.session.add(viewer)
    db.session.flush()
    return viewer


def _campaign(db, owner, now, **overrides):
    values = {
        "user_id": owner.id,
        "title": "Delivery test ad",
        "image": "https://cdn.example.test/ad.jpg",
        "target_url": "https://ads.example.test",
        "status": "active",
        "payment_status": "paid",
        "start_date": now - timedelta(days=1),
        "end_date": now + timedelta(days=1),
        "budget": 100,
        "daily_budget": 10,
        "duration_days": 2,
        "placement": "dashboard-top",
    }
    values.update(overrides)
    ad = AdCampaign(**values)
    db.session.add(ad)
    db.session.flush()
    return ad


def test_shared_delivery_requires_paid_approved_in_date_and_matching_ads(db, user):
    now = utcnow()
    viewer = _viewer(db, user)
    valid = _campaign(db, user, now)
    _campaign(db, user, now, title="unpaid", payment_status="pending")
    _campaign(db, user, now, title="unapproved", status="pending")
    _campaign(db, user, now, title="not started", start_date=now + timedelta(days=1))
    _campaign(db, user, now, title="expired", end_date=now)
    _campaign(db, user, now, title="wrong viewer", target_country="Ghana")
    db.session.commit()

    eligible = eligible_campaigns(viewer, ["dashboard-top"], now)
    assert valid in eligible
    assert not any(ad.title in {"unpaid", "unapproved", "not started", "expired", "wrong viewer"} for ad in eligible)


def test_shared_delivery_matches_profile_targeting_fields(db, user):
    now = utcnow()
    viewer = _viewer(db, user)
    viewer.educational_level = "University"
    viewer.occupation = "Teacher"
    viewer.interests = '["hiking", "books"]'
    matching = _campaign(
        db,
        user,
        now,
        target_education='["University"]',
        target_occupation='["Teacher"]',
        target_relationship='["Single"]',
        target_interests='["hiking"]',
    )
    db.session.commit()

    assert matching in eligible_campaigns(viewer, ["dashboard-top"], now)
    viewer.interests = '["books"]'
    db.session.commit()
    assert matching not in eligible_campaigns(viewer, ["dashboard-top"], now)

    AdCampaign.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    db.session.delete(viewer)
    db.session.commit()


def test_all_empty_and_null_targeting_values_never_restrict_delivery(db, user):
    now = utcnow()
    viewer = _viewer(db, user)
    viewer.educational_level = None
    viewer.occupation = None
    viewer.marital_status = None
    viewer.gender = "Other"
    ads = []
    for field in (
        "target_education",
        "target_occupation",
        "target_relationship",
        "target_language",
    ):
        for value in ("all", '"all"'):
            ads.append(
                _campaign(
                    db,
                    user,
                    now,
                    title=f"{field} {value}",
                    target_gender='"all"',
                    target_country="",
                    target_state=None,
                    target_city="all",
                    target_countries='"all"',
                    **{field: value},
                )
            )
    unrestricted = _campaign(
        db,
        user,
        now,
        target_education="",
        target_occupation=None,
        target_relationship="[]",
        target_language=None,
        target_country="",
        target_state=None,
        target_city="",
        target_countries=None,
    )
    db.session.commit()

    eligible = eligible_campaigns(viewer, ["dashboard-top"], now)
    assert set(ads + [unrestricted]).issubset(set(eligible))

    AdCampaign.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    db.session.delete(viewer)
    db.session.commit()


def test_legacy_age_65_default_no_longer_hides_older_viewers(db, user):
    from datetime import date

    now = utcnow()
    viewer = _viewer(db, user)
    viewer.dob = date(now.year - 80, now.month, now.day)
    ad = _campaign(db, user, now, target_age_min=18, target_age_max=None)
    db.session.commit()

    assert ad in eligible_campaigns(viewer, ["dashboard-top"], now)

    AdCampaign.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    db.session.delete(viewer)
    db.session.commit()


def test_weighted_rotation_includes_every_eligible_ad_and_favors_larger_budgets(monkeypatch):
    import ads.delivery as delivery

    ads = [
        SimpleNamespace(id="small", daily_budget=1),
        SimpleNamespace(id="medium", daily_budget=10),
        SimpleNamespace(id="large", daily_budget=100),
    ]
    all_selected = pick(ads, len(ads))
    assert {ad.id for ad in all_selected} == {"small", "medium", "large"}

    rng = delivery.random.Random(20261210)
    monkeypatch.setattr(delivery.random, "random", rng.random)
    counts = {ad.id: 0 for ad in ads}
    for _ in range(1000):
        counts[pick(ads, 1)[0].id] += 1

    assert counts["large"] > counts["medium"] > counts["small"]
