from datetime import date, timedelta
from types import SimpleNamespace

from flask import render_template_string

from ads.delivery import feed_candidates, group_feed_cadence
from models import (
    AdCampaign, FeedPromotionEvent, Group, MatchmakingPackage,
    MatchmakingPayments, MatchmakingRequest, Post, User,
)
from time_utils import utcnow
from users.user import get_active_sponsored_items_for_user, get_group_sponsored_items_for_user
from utils.matchmaking_boosts import featured_boosts_for_viewer


def test_public_group_renders_paid_ad_after_five_posts_and_never_leaks_group_id(client, db, user, app, request):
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

    def cleanup():
        Post.query.filter_by(group_id=group.id).delete(synchronize_session=False)
        db.session.delete(ad)
        db.session.delete(group)
        db.session.delete(viewer)
        db.session.commit()

    request.addfinalizer(cleanup)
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


def test_paid_feed_candidates_take_priority_over_admin_and_house(db, user, request):
    viewer = User(
        first_name="Feed", last_name="Viewer", email="feed-ad-viewer@example.test",
        phone_number="+2348000000112", country="Nigeria", city="Lagos", state="Lagos",
        dob=date(1990, 1, 1), gender="Female", marital_status="Single", is_active=True,
        password_hash="test-only",
    )
    db.session.add(viewer)
    db.session.flush()
    now = utcnow()
    ad = AdCampaign(
        user_id=user.id, title="Paid priority", status="active", payment_status="paid",
        start_date=now - timedelta(days=1), end_date=now + timedelta(days=1),
        budget=10, daily_budget=10, duration_days=2, placement="sponsored",
    )
    db.session.add(ad)
    db.session.commit()

    def cleanup():
        db.session.delete(ad)
        db.session.delete(viewer)
        db.session.commit()

    request.addfinalizer(cleanup)
    assert {item["kind"] for item in feed_candidates(viewer, now)} == {"campaign"}
    assert group_feed_cadence() == (5, 10)


def test_house_banner_fills_feed_card_without_changing_paid_card(app):
    def render(item):
        with app.test_request_context():
            return render_template_string(
                "{% include 'partials/_sponsored_placement.html' %}",
                sponsored_items=[item], feed_position=6,
            )

    house = render({
        "kind": "house", "item_type": "house", "raw_id": 1,
        "title": "Kimbela community", "badge": "Sponsored",
        "sponsor_name": "Kimbela", "image_url": "/static/assets/img/banner-feed-scroll.jpeg",
    })
    assert 'style="aspect-ratio: 8 / 3;"' in house
    assert 'class="block w-full h-full object-cover"' in house
    assert 'md:w-48' not in house

    paid = render({
        "kind": "campaign", "item_type": "campaign", "raw_id": 9,
        "title": "Paid campaign", "badge": "Sponsored",
        "sponsor_name": "Advertiser", "image_url": "https://example.test/ad.jpg",
        "target_url": "https://example.test", "call_to_action": "Learn More",
    })
    assert 'md:w-48' in paid
    assert 'href="https://example.test"' in paid


def test_verified_boost_appears_in_public_and_private_group_feeds_and_pagination(client, db, user, request):
    now = utcnow()
    viewer = User(
        first_name="Group", last_name="Reader", email="group-boost-viewer@example.test",
        phone_number="+2348000000114", country="Nigeria", gender="Female",
        city="Lagos", state="Lagos", marital_status="Single",
        dob=date(1990, 1, 1), is_active=True, password_hash="test-only",
    )
    boosted = User(
        first_name="Boosted", last_name="Member", email="group-boost-owner@example.test",
        phone_number="+2348000000115", country="Nigeria", gender="Male",
        city="Lagos", state="Lagos", marital_status="Single",
        dob=date(1991, 1, 1), is_active=True, password_hash="test-only",
    )
    package = MatchmakingPackage(name="Group boost test", price=5, duration_days=30)
    db.session.add_all([viewer, boosted, package])
    db.session.flush()
    request_row = MatchmakingRequest(
        user_id=boosted.id, package_id=package.id,
        about_you="Verified boosted profile", ideal_partner="A kind person",
        status="active", payment_status="completed",
        end_date=now + timedelta(days=30),
    )
    db.session.add(request_row)
    db.session.flush()
    payment = MatchmakingPayments(
        user_id=boosted.id, matchmaking_request_id=request_row.id,
        package_id=package.id, amount=5, status="completed", payment_status="paid",
    )
    db.session.add(payment)
    public = Group(name="Public boost test", created_by=user.id, is_private=False, is_active=True)
    private = Group(name="Private boost test", created_by=user.id, is_private=True, is_active=True)
    db.session.add_all([public, private])
    db.session.flush()
    private.members.append(viewer)
    for group in (public, private):
        for number in range(15):
            db.session.add(Post(content=f"Group post {number}", author_id=user.id, group_id=group.id))
    db.session.commit()

    created_campaign_ids = []

    def cleanup():
        for campaign_id in created_campaign_ids:
            campaign = db.session.get(AdCampaign, campaign_id)
            if campaign is not None:
                db.session.delete(campaign)
        Post.query.filter(Post.group_id.in_([public.id, private.id])).delete(synchronize_session=False)
        private.members.remove(viewer)
        db.session.delete(public)
        db.session.delete(private)
        db.session.delete(payment)
        db.session.delete(request_row)
        db.session.delete(package)
        db.session.delete(viewer)
        db.session.delete(boosted)
        db.session.commit()

    request.addfinalizer(cleanup)
    assert [boost.id for boost in featured_boosts_for_viewer(viewer, now=now).items] == [request_row.id]
    assert any(item["is_boost"] for item in get_group_sponsored_items_for_user(public, viewer, now))
    with client.session_transaction() as session:
        session["_user_id"] = str(viewer.id)
        session["_fresh"] = True
    for group in (public, private):
        first_page = client.get(f"/groups/{group.id}")
        assert first_page.status_code == 200
        assert b"Group post 0" in first_page.data or b"Group post 14" in first_page.data

        next_batch = client.get(f"/groups/{group.id}/posts?page=2&seen=10")
        assert next_batch.status_code == 200
        rendered = first_page.get_data(as_text=True) + next_batch.get_json()["posts_html"]
        assert "Sponsored Profile" in rendered
        assert "Boosted Member" in rendered

    paid_campaign = AdCampaign(
        user_id=user.id, title="Paid group campaign", status="active", payment_status="paid",
        start_date=now - timedelta(days=1), end_date=now + timedelta(days=1),
        budget=20, daily_budget=10, duration_days=2, placement="sponsored",
    )
    db.session.add(paid_campaign)
    db.session.commit()
    created_campaign_ids.append(paid_campaign.id)
    assert get_group_sponsored_items_for_user(public, viewer, now)[0]["item_type"] == "campaign"
    private_items = get_group_sponsored_items_for_user(private, viewer, now)
    assert private_items and all(item["is_boost"] for item in private_items)


def test_verified_boost_pages_rotate_beyond_the_newest_six(user, monkeypatch):
    older_boost = SimpleNamespace(
        id=987,
        user=SimpleNamespace(
            id=98765, first_name="Older", last_name="Boost", public_id="older-boost",
            dob=date(1990, 1, 1), show_age_on_profile=False,
            city="Lagos", country="Nigeria", gender="Female",
            profile_pic=None, bio=None, about_me=None,
        ),
        image=None, about_you="A verified older boost",
    )
    calls = []

    def verified_page(viewer, *, page=1, per_page=6, now=None):
        calls.append(page)
        return SimpleNamespace(pages=2, items=[older_boost] if page == 2 else [])

    monkeypatch.setattr("users.user.eligible_campaigns", lambda *_args: [])
    monkeypatch.setattr("ads.delivery.feed_candidates", lambda *_args: [])
    monkeypatch.setattr("utils.matchmaking_boosts.featured_boosts_for_viewer", verified_page)
    monkeypatch.setattr("users.user.random.randint", lambda _first, _last: 2)

    items = get_active_sponsored_items_for_user(user, utcnow())
    assert calls == [1, 2]
    assert [item["user_id"] for item in items if item["is_boost"]] == [98765]


def test_verified_boost_precedes_fallback_when_candidate_is_not_selected(user, monkeypatch):
    # A zero-budget candidate returned upstream cannot win paid delivery.
    monkeypatch.setattr(
        "users.user.eligible_campaigns",
        lambda *_args: [SimpleNamespace(daily_budget=0)],
    )
    fallbacks = [
        {"id": "admin_1", "item_type": "admin", "is_boost": False},
        {"id": "house_1", "item_type": "house", "is_boost": False},
    ]
    monkeypatch.setattr("ads.delivery.feed_candidates", lambda *_args: fallbacks)
    boosted_user = SimpleNamespace(
        id=98766, first_name="Verified", last_name="Boost", public_id="verified-boost",
        dob=date(1990, 1, 1), show_age_on_profile=False,
        city="Lagos", country="Nigeria", gender="Female",
        profile_pic=None, bio=None, about_me=None,
    )
    verified_boost = SimpleNamespace(
        id=988, user=boosted_user, image=None, about_you="Verified paid boost",
    )
    monkeypatch.setattr(
        "utils.matchmaking_boosts.featured_boosts_for_viewer",
        lambda *_args, **_kwargs: SimpleNamespace(pages=1, items=[verified_boost]),
    )

    items = get_active_sponsored_items_for_user(user, utcnow())
    assert [item["id"] for item in items] == ["boost_988", "admin_1", "house_1"]

    paid = {"id": "ad_9", "kind": "campaign", "item_type": "campaign", "is_boost": False}
    monkeypatch.setattr("ads.delivery.feed_candidates", lambda *_args: [paid])
    items = get_active_sponsored_items_for_user(user, utcnow())
    assert items[0]["id"] == "ad_9"


def test_house_feed_events_are_deduplicated_by_kind_and_bucket(db, user):
    from ads.feed_promotion_tracking import record_feed_promotion_event
    now = utcnow()
    assert record_feed_promotion_event("house", 1, user, "impression", now)
    assert not record_feed_promotion_event("house", 1, user, "impression", now)
    assert record_feed_promotion_event("house", 2, user, "impression", now)
    assert FeedPromotionEvent.query.filter_by(user_id=user.id, ad_kind="house").count() == 2


def test_private_and_matchmaking_groups_without_boosts_have_no_ad_slots(client, db, user, app, monkeypatch):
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
