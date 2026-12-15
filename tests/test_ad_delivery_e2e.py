"""Mocked checkout-to-expiry ad delivery lifecycle."""
from datetime import timedelta
import uuid

from models import AdCampaign, PaymentTransaction, User
from payments.payment_service import BasePaymentService
from payments.payment_service_ad import AdCampaignPaymentService
from time_utils import utcnow
from ads.delivery import eligible_campaigns
from extensions import limiter


def test_mocked_public_ad_payment_approval_delivery_tracking_and_expiry(
    client, db, user, monkeypatch
):
    monkeypatch.setattr(limiter, "enabled", False)
    monkeypatch.delenv("AD_VIEWS_PER_USD", raising=False)
    reference = f"KIMBELA_AD_E2E_{uuid.uuid4().hex}"
    monkeypatch.setattr("payments.payments._get_dashboard_ad_usd_to_ngn_rate", lambda: 1.0)
    viewer = User(
        first_name="Ad", last_name="Viewer", email=f"ad-viewer-{uuid.uuid4().hex}@example.test",
        phone_number=f"+234{uuid.uuid4().int % 10**10:010d}",
        dob=user.dob, gender="Other", city="Test", country="Testland", state="TS",
        marital_status="Single", is_active=True,
    )
    viewer.set_password("ViewerPassw0rd!")
    db.session.add(viewer)
    db.session.commit()

    def create_mock_payment(_service, advertiser, campaign, currency, gateway):
        transaction = PaymentTransaction(
            user_id=advertiser.id,
            campaign_id=campaign.id,
            amount=campaign.budget,
            currency=currency,
            gateway=gateway,
            gateway_reference=reference,
            status="pending",
            transaction_type="ad_campaign",
        )
        db.session.add(transaction)
        db.session.commit()
        return {
            "success": True,
            "payment_url": "https://payments.example.test/mock-checkout",
            "gateway_payment_id": reference,
        }

    monkeypatch.setattr(
        AdCampaignPaymentService, "create_ad_campaign_payment", create_mock_payment
    )
    created = client.post(
        "/public/create-campaign",
        json={
            "contact_name": "Mock Advertiser",
            "contact_email": f"mock-ad-{uuid.uuid4().hex}@example.test",
            "title": "Lifecycle test ad",
            "target_url": "https://advertiser.example.test/offer",
            "daily_budget": 5,
            "duration_days": 7,
            "placement": "sponsored",
        },
    )
    assert created.status_code == 200
    campaign_id = created.get_json()["campaign_id"]
    campaign = db.session.get(AdCampaign, campaign_id)
    assert campaign.status == "pending" and campaign.payment_status == "pending"

    checkout = client.post(
        "/public/initiate-payment",
        json={
            "campaign_id": campaign_id,
            "checkout_token": created.get_json()["checkout_token"],
            "currency": "USD",
            "gateway": "flutterwave",
        },
    )
    assert checkout.status_code == 200
    transaction = PaymentTransaction.query.filter_by(gateway_reference=reference).one()
    assert transaction.status == "pending"
    assert campaign not in eligible_campaigns(viewer, ["sponsored"], utcnow())

    monkeypatch.setattr(
        BasePaymentService,
        "resolve_flutterwave_verification",
        lambda *args, **kwargs: {
            "success": True,
            "data": {
                "id": 987654321,
                "status": "successful",
                "tx_ref": reference,
                "amount": campaign.budget,
                "currency": "USD",
            },
        },
    )
    assert AdCampaignPaymentService().handle_ad_payment_success(transaction.id, {"id": 987654321})
    db.session.refresh(campaign)
    assert campaign.payment_status == "paid" and campaign.status == "in_review"
    assert campaign not in eligible_campaigns(viewer, ["sponsored"], utcnow())

    rejected = AdCampaign(
        user_id=campaign.user_id, title="Rejected", budget=5, daily_budget=5,
        duration_days=1, placement="sponsored", status="rejected",
        payment_status="paid", start_date=utcnow() - timedelta(days=1),
        end_date=utcnow() + timedelta(days=1),
    )
    unpaid = AdCampaign(
        user_id=campaign.user_id, title="Unpaid", budget=5, daily_budget=5,
        duration_days=1, placement="sponsored", status="active",
        payment_status="pending", start_date=utcnow() - timedelta(days=1),
        end_date=utcnow() + timedelta(days=1),
    )
    db.session.add_all([rejected, unpaid])
    db.session.commit()

    user.is_admin = True
    user.is_super_admin = True
    db.session.commit()
    login = client.post(
        "/login", data={"email": user.email, "password": "StrongPassw0rd!"}
    )
    assert login.status_code in {200, 302}
    approved = client.post(f"/admin/ad_campaigns/{campaign.id}/approve")
    assert approved.status_code == 200, approved.location
    db.session.refresh(campaign)
    assert campaign.status == "active" and campaign.payment_status == "paid"
    assert campaign in eligible_campaigns(viewer, ["sponsored"], utcnow())
    assert rejected not in eligible_campaigns(viewer, ["sponsored"], utcnow())
    assert unpaid not in eligible_campaigns(viewer, ["sponsored"], utcnow())

    client.get("/logout")
    viewer_login = client.post(
        "/login", data={"email": viewer.email, "password": "ViewerPassw0rd!"}
    )
    assert viewer_login.status_code in {200, 302}
    with client.session_transaction() as session:
        assert session.get("_user_id") == str(viewer.id)
    assert campaign in eligible_campaigns(viewer, ["sponsored"], utcnow())
    impression1 = client.post(f"/api/ads/{campaign.id}/impression", json={})
    impression2 = client.post(f"/api/ads/{campaign.id}/impression", json={})
    click1 = client.post(f"/api/ads/{campaign.id}/click", json={})
    click2 = client.post(f"/api/ads/{campaign.id}/click", json={})
    assert impression1.get_json()["counted"] is True, impression1.get_json()
    assert impression2.get_json()["counted"] is False
    assert click1.get_json()["counted"] is True
    assert click2.get_json()["counted"] is False
    db.session.refresh(campaign)
    assert campaign.impressions == 1 and campaign.clicks == 1

    campaign.end_date = utcnow() - timedelta(seconds=1)
    db.session.commit()
    assert campaign not in eligible_campaigns(viewer, ["sponsored"], utcnow())
