from datetime import date, timedelta
import uuid

from ads.delivery import eligible_campaigns
from ads.tracking import record_ad_event
from extensions import db
from models import AdCampaign, AdEvent, User
from time_utils import utcnow


def _viewer(db, owner):
    viewer = User(
        first_name="Ad",
        last_name="Viewer",
        email=f"ad-viewer-{uuid.uuid4().hex}@example.test",
        password_hash="test-only",
        phone_number=f"+234{uuid.uuid4().int % 10**10:010d}",
        dob=date(1980, 1, 1),
        gender="Other",
        city="Lagos",
        state="Lagos",
        country="Nigeria",
        marital_status="Single",
        is_active=True,
    )
    db.session.add(viewer)
    db.session.commit()
    return viewer


def _campaign(db, owner, *, now=None, budget=10, purchased=None):
    now = now or utcnow()
    campaign = AdCampaign(
        user_id=owner.id,
        title="Tracking test ad",
        image="https://cdn.example.test/tracking.jpg",
        target_url="https://ads.example.test/tracking",
        status="active",
        payment_status="paid",
        start_date=now - timedelta(days=1),
        end_date=now + timedelta(days=1),
        budget=budget,
        daily_budget=budget,
        duration_days=2,
        placement="sponsored",
        impressions_purchased=purchased,
    )
    db.session.add(campaign)
    db.session.commit()
    return campaign


def _cleanup(db, campaign, viewer):
    AdEvent.query.filter_by(campaign_id=campaign.id).delete(synchronize_session=False)
    db.session.delete(campaign)
    db.session.delete(viewer)
    db.session.commit()


def test_impression_events_are_deduplicated_and_increment_once(db, user):
    viewer = _viewer(db, user)
    now = utcnow().replace(minute=4, second=0, microsecond=0)
    campaign = _campaign(db, user, now=now)

    assert record_ad_event(campaign.id, viewer, "impression", now)
    assert not record_ad_event(campaign.id, viewer, "impression", now + timedelta(minutes=5))
    db.session.refresh(campaign)
    assert campaign.impressions == 1
    assert AdEvent.query.filter_by(campaign_id=campaign.id, event_type="impression").count() == 1

    _cleanup(db, campaign, viewer)


def test_click_events_are_deduplicated_and_increment_once(db, user):
    viewer = _viewer(db, user)
    now = utcnow().replace(second=0, microsecond=0)
    campaign = _campaign(db, user, now=now)

    assert record_ad_event(campaign.id, viewer, "click", now)
    assert not record_ad_event(campaign.id, viewer, "click", now + timedelta(seconds=30))
    db.session.refresh(campaign)
    assert campaign.clicks == 1
    assert AdEvent.query.filter_by(campaign_id=campaign.id, event_type="click").count() == 1

    _cleanup(db, campaign, viewer)


def test_signed_in_viewer_records_api_impressions(client, db, user):
    viewer = _viewer(db, user)
    campaign = _campaign(db, user)
    with client.session_transaction() as session:
        session["_user_id"] = str(viewer.id)
        session["_fresh"] = True

    response = client.post(f"/api/ads/{campaign.id}/impression", json={})

    assert response.status_code == 200
    assert response.get_json() == {"success": True, "counted": True}
    db.session.refresh(campaign)
    assert campaign.impressions == 1
    _cleanup(db, campaign, viewer)


def test_three_impression_frequency_cap_is_enforced_per_viewer(db, user, monkeypatch):
    monkeypatch.delenv("AD_VIEWS_PER_USD", raising=False)
    viewer = _viewer(db, user)
    now = utcnow().replace(hour=8, minute=0, second=0, microsecond=0)
    campaign = _campaign(db, user, now=now)

    for offset in (0, 30, 60):
        assert record_ad_event(campaign.id, viewer, "impression", now + timedelta(minutes=offset))

    assert not record_ad_event(campaign.id, viewer, "impression", now + timedelta(minutes=90))
    assert campaign not in eligible_campaigns(viewer, ["sponsored"], now + timedelta(minutes=90))
    assert AdEvent.query.filter_by(
        campaign_id=campaign.id, user_id=viewer.id, event_type="impression"
    ).count() == 3

    _cleanup(db, campaign, viewer)


def test_budget_view_limit_uses_configured_views_per_usd(db, user, monkeypatch):
    monkeypatch.setenv("AD_VIEWS_PER_USD", "240")
    viewer = _viewer(db, user)
    now = utcnow().replace(minute=0, second=0, microsecond=0)
    campaign = _campaign(db, user, now=now, budget=0.01, purchased=2)

    assert record_ad_event(campaign.id, viewer, "impression", now)
    assert record_ad_event(campaign.id, viewer, "impression", now + timedelta(minutes=30))
    assert not record_ad_event(campaign.id, viewer, "impression", now + timedelta(minutes=60))
    db.session.refresh(campaign)
    assert campaign.impressions == 2

    _cleanup(db, campaign, viewer)


def test_unset_view_pacing_does_not_stop_rotation(db, user, monkeypatch):
    monkeypatch.delenv("AD_VIEWS_PER_USD", raising=False)
    viewer = _viewer(db, user)
    now = utcnow()
    campaign = _campaign(db, user, now=now, budget=0.01, purchased=0)
    campaign.impressions = 100
    db.session.commit()

    assert campaign in eligible_campaigns(viewer, ["sponsored"], now)
    _cleanup(db, campaign, viewer)


def test_paid_legacy_campaign_without_allowance_keeps_running_when_pacing_enabled(
    db, user, monkeypatch
):
    monkeypatch.setenv("AD_VIEWS_PER_USD", "240")
    viewer = _viewer(db, user)
    now = utcnow()
    campaign = _campaign(db, user, now=now, budget=10, purchased=None)
    campaign.impressions = 5000
    db.session.commit()

    assert campaign in eligible_campaigns(viewer, ["sponsored"], now)
    assert record_ad_event(campaign.id, viewer, "impression", now)

    _cleanup(db, campaign, viewer)
