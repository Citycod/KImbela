"""Preview-only free checkout never creates a completed provider payment."""

import uuid

from ads.delivery import eligible_campaigns
from extensions import limiter
from models import AdCampaign, MatchmakingPayments, PaymentTransaction, SiteSetting, User
from payments.browse_access import BrowseAccessPaymentService, get_matchmaking_access_status
from payments.payment_service import MatchmakingPaymentService
from tests.test_matchmaking_pricing import _boost_rows
from time_utils import utcnow


def _mode(app, db, enabled):
    app.config["PREVIEW_FREE_CHECKOUT_ALLOWED"] = True
    SiteSetting.set_value("marketplace_payments_enabled", "0" if enabled else "1")
    db.session.commit()


def test_preview_free_ad_requires_review_and_stops_when_paid_mode_returns(app, db, client, user, monkeypatch):
    monkeypatch.setattr(limiter, "enabled", False)
    monkeypatch.setattr("payments.payment_service.BasePaymentService.get_ngn_rate", lambda *args, **kwargs: 1600.0)
    _mode(app, db, True)
    try:
        viewer = User(
            first_name="Preview", last_name="Viewer", email=f"viewer-{uuid.uuid4().hex}@example.test",
            phone_number=f"+234{uuid.uuid4().int % 10**10:010d}", dob=user.dob,
            gender="Other", city="Test", country="Testland", state="TS",
            marital_status="Single", is_active=True,
        )
        viewer.set_password("ViewerPassw0rd!")
        db.session.add(viewer)
        db.session.commit()
        created = client.post("/public/create-campaign", json={
            "contact_name": "Preview Advertiser",
            "contact_email": f"preview-ad-{uuid.uuid4().hex}@example.test",
            "title": "Preview-only test ad", "target_url": "https://example.test/offer",
            "daily_budget": 5, "duration_days": 3, "placement": "sponsored",
        })
        assert created.status_code == 200
        campaign_id = created.get_json()["campaign_id"]
        checkout = client.post("/public/initiate-payment", json={
            "campaign_id": campaign_id, "checkout_token": created.get_json()["checkout_token"],
        })
        assert checkout.status_code == 200 and checkout.get_json()["free_preview"] is True
        campaign = db.session.get(AdCampaign, campaign_id)
        assert campaign.status == "in_review" and campaign.payment_status == "preview_free"
        assert PaymentTransaction.query.filter_by(campaign_id=campaign_id).count() == 0
        repeated = client.post("/public/initiate-payment", json={
            "campaign_id": campaign_id, "checkout_token": created.get_json()["checkout_token"],
        })
        assert repeated.status_code == 400
        assert campaign not in eligible_campaigns(viewer, ["sponsored"], utcnow())

        user.is_admin = True
        user.is_super_admin = True
        db.session.commit()
        login = client.post("/login", data={"email": user.email, "password": "StrongPassw0rd!"})
        assert login.status_code in {200, 302}
        approved = client.post(f"/admin/ad_campaigns/{campaign_id}/approve")
        assert approved.status_code == 200
        assert campaign in eligible_campaigns(viewer, ["sponsored"], utcnow())
        _mode(app, db, False)
        assert campaign not in eligible_campaigns(viewer, ["sponsored"], utcnow())
    finally:
        _mode(app, db, False)
        app.config["PREVIEW_FREE_CHECKOUT_ALLOWED"] = False


def test_preview_free_find_match_access_expires_on_paid_toggle(app, db, user):
    _mode(app, db, True)
    try:
        with app.test_request_context():
            result = BrowseAccessPaymentService().create_payment(user)
        assert result["success"] and result["free_preview"]
        transaction = PaymentTransaction.query.filter_by(user_id=user.id, gateway="preview_free").one()
        assert transaction.amount == 0 and transaction.status == "preview_free"
        assert get_matchmaking_access_status(user.id)["active"]
        _mode(app, db, False)
        assert not get_matchmaking_access_status(user.id)["active"]
    finally:
        _mode(app, db, False)
        app.config["PREVIEW_FREE_CHECKOUT_ALLOWED"] = False


def test_preview_free_boost_has_distinct_status_and_no_provider_call(app, db, user, monkeypatch):
    package, request_row = _boost_rows(db, user)
    _mode(app, db, True)
    monkeypatch.setattr(MatchmakingPaymentService, "_http_request", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Provider called")))
    try:
        with app.test_request_context():
            result = MatchmakingPaymentService().create_matchmaking_payment(user, request_row, package)
        assert result["success"] and result["free_preview"]
        payment = MatchmakingPayments.query.filter_by(matchmaking_request_id=request_row.id).one()
        assert payment.amount == 0 and payment.payment_status == "preview_free"
        assert request_row.status == "active" and request_row.payment_status == "preview_free"
        original_end_date = request_row.end_date
        with app.test_request_context():
            repeated = MatchmakingPaymentService().create_matchmaking_payment(user, request_row, package)
        assert repeated["payment_id"] == payment.id
        assert MatchmakingPayments.query.filter_by(matchmaking_request_id=request_row.id).count() == 1
        assert request_row.end_date == original_end_date
        _mode(app, db, False)
        assert payment.payment_status != "paid"
    finally:
        _mode(app, db, False)
        app.config["PREVIEW_FREE_CHECKOUT_ALLOWED"] = False
