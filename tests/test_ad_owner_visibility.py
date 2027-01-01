"""Owners and staff can inspect campaigns without inflating paid metrics."""

from datetime import date, timedelta
import uuid

import pytest
from flask import g

from ads.delivery import _matches, eligible_campaigns, feed_candidates
from ads.feed_promotion_tracking import record_feed_promotion_event
from models import AdCampaign, AdEvent, FeedPromotionEvent, User
from time_utils import utcnow


@pytest.fixture
def campaign_and_viewers(db, user, request):
    def member(label, admin=False):
        account = User(
            first_name=label, last_name="Viewer",
            email=f"ad-{label.lower()}-{uuid.uuid4().hex}@example.test",
            phone_number=f"+234{uuid.uuid4().int % 10**10:010d}",
            dob=date(1990, 1, 1), gender="Female", city="Lagos",
            country="Nigeria" if admin else "Ghana", state="Lagos", marital_status="Single",
            is_active=True, is_admin=admin,
        )
        account.set_password("TestPassw0rd!")
        db.session.add(account)
        return account

    admin = member("Admin", admin=True)
    viewer = member("Other")
    db.session.flush()
    now = utcnow()
    campaign = AdCampaign(
        user_id=user.id, title="Visible approved campaign",
        description="The campaign creative", image="https://res.cloudinary.com/test-cloud/image/upload/ad.jpg",
        target_url="https://example.test/offer", status="active", payment_status="paid",
        start_date=now - timedelta(days=1), end_date=now + timedelta(days=1),
        budget=20, daily_budget=10, duration_days=2, placement="sponsored",
        target_country="Ghana",
    )
    db.session.add(campaign)
    db.session.commit()

    def cleanup():
        AdEvent.query.filter_by(campaign_id=campaign.id).delete(synchronize_session=False)
        db.session.delete(campaign)
        db.session.delete(admin)
        db.session.delete(viewer)
        db.session.commit()

    request.addfinalizer(cleanup)
    return campaign, user, admin, viewer


def _login_as(client, account):
    with client.session_transaction() as session:
        session.clear()
        session["_user_id"] = str(account.id)
        session["_fresh"] = True
    g.pop("_login_user", None)


def test_owner_and_admin_can_see_paid_ad_without_counting_their_activity(
    client, db, campaign_and_viewers, monkeypatch
):
    monkeypatch.delenv("AD_VIEWS_PER_USD", raising=False)
    campaign, owner, admin, viewer = campaign_and_viewers
    now = utcnow()
    for account in (owner, admin, viewer):
        assert campaign in eligible_campaigns(account, ["sponsored"], now)
        assert any(
            item["kind"] == "campaign" and item["raw_id"] == campaign.id
            for item in feed_candidates(account, now)
        )

    for account in (owner, admin):
        _login_as(client, account)
        for event_type in ("impression", "click"):
            response = client.post(f"/api/ads/{campaign.id}/{event_type}", json={})
            assert response.status_code == 200
            assert response.get_json()["counted"] is False

    db.session.refresh(campaign)
    assert (campaign.impressions, campaign.clicks) == (0, 0)
    assert AdEvent.query.filter_by(campaign_id=campaign.id).count() == 0
    assert record_feed_promotion_event("house", 1, admin, "impression") is False
    assert FeedPromotionEvent.query.filter_by(user_id=admin.id).count() == 0

    _login_as(client, viewer)
    response = client.post(f"/api/ads/{campaign.id}/impression", json={})
    assert response.status_code == 200
    assert response.get_json()["counted"] is True


def test_advertiser_blocks_apply_before_owner_and_admin_targeting_bypass(
    db, campaign_and_viewers
):
    campaign, owner, admin, viewer = campaign_and_viewers
    blocks = User._blocked_users
    now = utcnow()

    def assert_blocked(blocker, blocked, account):
        db.session.execute(blocks.insert().values(
            blocker_id=blocker.id, blocked_id=blocked.id, created_at=now,
        ))
        db.session.commit()
        try:
            assert not _matches(campaign, account, now)
            assert campaign not in eligible_campaigns(account, ["sponsored"], now)
        finally:
            db.session.execute(blocks.delete().where(
                blocks.c.blocker_id == blocker.id,
                blocks.c.blocked_id == blocked.id,
            ))
            db.session.commit()

    assert_blocked(owner, owner, owner)
    assert_blocked(admin, owner, admin)
    assert_blocked(owner, admin, admin)
    assert_blocked(owner, viewer, viewer)

    admin.is_admin = False
    admin.is_super_admin = True
    db.session.commit()
    try:
        assert_blocked(owner, admin, admin)
    finally:
        admin.is_admin = True
        admin.is_super_admin = False
        db.session.commit()

    viewer.is_ai_persona = True
    db.session.commit()
    try:
        assert not _matches(campaign, viewer, now)
        assert campaign not in eligible_campaigns(viewer, ["sponsored"], now)
    finally:
        viewer.is_ai_persona = False
        db.session.commit()


def test_campaign_performance_is_visible_only_to_owner_and_admin(
    client, app, db, campaign_and_viewers, monkeypatch
):
    campaign, owner, admin, viewer = campaign_and_viewers
    monkeypatch.setitem(app.config, "CLOUDINARY_CLOUD_NAME", "test-cloud")
    campaign.impressions = 7
    campaign.clicks = 2
    db.session.commit()

    _login_as(client, owner)
    listing = client.get("/my-ad-campaigns")
    assert listing.status_code == 200
    assert b"Visible approved campaign" in listing.data
    detail = client.get(f"/ad-campaigns/{campaign.id}/performance")
    assert detail.status_code == 200
    assert b"28.57%" in detail.data
    assert b"ad.jpg" in detail.data

    _login_as(client, viewer)
    assert client.get(f"/ad-campaigns/{campaign.id}/performance").status_code == 404
    assert b"Visible approved campaign" not in client.get("/my-ad-campaigns").data

    _login_as(client, admin)
    assert client.get(f"/ad-campaigns/{campaign.id}/performance").status_code == 200
    admin.is_super_admin = True
    db.session.commit()
    admin_page = client.get("/admin/ads")
    assert admin_page.status_code == 200
    assert b"View performance" in admin_page.data
    assert b"28.57% CTR" in admin_page.data
