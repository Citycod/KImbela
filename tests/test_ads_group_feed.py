from datetime import date, timedelta

from ads.delivery import feed_candidates, group_feed_cadence
from models import AdCampaign, FeedPromotionEvent, Group, Post, User
from time_utils import utcnow


def test_public_group_renders_paid_ad_after_five_posts_and_never_leaks_group_id(client, db, user, app):
    viewer = User(
        first_name="Group", last_name="Viewer", email="group-ad-viewer@example.test",
        phone_number="+2348000000111", country="Nigeria", city="Lagos", state="Lagos",
        dob=date(1990, 1, 1), gender="Female", marital_status="Single", is_active=True,
        password_hash="test-only",
    )
    viewer.set_password("test-only-password")
    db.session.add(viewer)
    db.session.flush()
    group = Group(name="Public ad test", created_by=user.id, is_private=False, is_active=True)
    db.session.add(group)
    db.session.flush()
    now = utcnow()
    ad = AdCampaign(
        user_id=user.id, title="Paid group ad", image="https://res.cloudinary.com/test-cloud/image/upload/paid.jpg",
        target_url="https://example.test/paid", status="active", payment_status="paid",
        start_date=now - timedelta(days=1), end_date=now + timedelta(days=1),
        budget=20, daily_budget=10, duration_days=2, placement="sponsored",
    )
    db.session.add(ad)
    for number in range(5):
        db.session.add(Post(content=f"Group post {number}", author_id=user.id, group_id=group.id))
    db.session.commit()
    app.config["CLOUDINARY_CLOUD_NAME"] = "test-cloud"
    with client.session_transaction() as session:
        session["_user_id"] = str(viewer.id)
        session["_fresh"] = True
    response = client.get(f"/groups/{group.id}")
    assert response.status_code == 200
    assert b'data-ad-kind="campaign"' in response.data
    assert b'data-ad-id="' + str(ad.id).encode() + b'"' in response.data
    assert b"Paid group ad" in response.data
    assert b"group_id=" not in response.data


def test_paid_feed_candidates_take_priority_over_admin_and_house(db, user):
    viewer = User(
        first_name="Feed", last_name="Viewer", email="feed-ad-viewer@example.test",
        phone_number="+2348000000112", country="Nigeria", city="Lagos", state="Lagos",
        dob=date(1990, 1, 1), gender="Female", marital_status="Single", is_active=True,
        password_hash="test-only",
    )
    db.session.add(viewer)
    db.session.flush()
    now = utcnow()
    db.session.add(AdCampaign(
        user_id=user.id, title="Paid priority", status="active", payment_status="paid",
        start_date=now - timedelta(days=1), end_date=now + timedelta(days=1),
        budget=10, daily_budget=10, duration_days=2, placement="sponsored",
    ))
    db.session.commit()
    assert {item["kind"] for item in feed_candidates(viewer, now)} == {"campaign"}
    assert group_feed_cadence() == (5, 10)


def test_house_feed_events_are_deduplicated_by_kind_and_bucket(db, user):
    from ads.feed_promotion_tracking import record_feed_promotion_event
    now = utcnow()
    assert record_feed_promotion_event("house", 1, user, "impression", now)
    assert not record_feed_promotion_event("house", 1, user, "impression", now)
    assert record_feed_promotion_event("house", 2, user, "impression", now)
    assert FeedPromotionEvent.query.filter_by(user_id=user.id, ad_kind="house").count() == 2


def test_private_and_matchmaking_groups_have_no_ad_slots(client, db, user, app, monkeypatch):
    admin_viewer = User(
        first_name="Demo", last_name="Admin", email="group-ad-admin@example.test",
        phone_number="+2348000000113", country="Nigeria", city="Lagos", state="Lagos",
        dob=date(1990, 1, 1), gender="Female", marital_status="Single",
        password_hash="test-only", is_active=True, is_admin=True,
    )
    db.session.add(admin_viewer)
    db.session.flush()
    private = Group(name="Private ad test", created_by=user.id, is_private=True, is_active=True)
    matchmaking = Group(name="Protected matchmaking ad test", created_by=user.id,
                        is_private=False, is_active=True)
    db.session.add_all([private, matchmaking])
    db.session.flush()
    private.members.append(admin_viewer)
    for group in (private, matchmaking):
        for number in range(5):
            db.session.add(Post(content=f"Private post {number}", author_id=user.id, group_id=group.id))
    db.session.commit()
    monkeypatch.setitem(app.config, "MATCHMAKING_GROUP_ID", matchmaking.id)
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_viewer.id)
        session["_fresh"] = True
    for group in (private, matchmaking):
        response = client.get(f"/groups/{group.id}")
        assert response.status_code == 200
        assert b'sponsored-feed-card' not in response.data
