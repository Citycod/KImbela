"""Ad destination normalization keeps the existing validation boundary."""

import uuid

import pytest

from ads.security import normalize_destination_url
from models import AdCampaign, PaymentTransaction, SiteSetting
from payments.payment_service_ad import AdCampaignPaymentService


@pytest.fixture(autouse=True)
def fixed_rate(monkeypatch):
    monkeypatch.setattr(
        "payments.payment_service.BasePaymentService.get_ngn_rate",
        lambda *args, **kwargs: 1600.0,
    )


def _campaign_data(url):
    return {
        "title": "Destination test", "target_url": url,
        "daily_budget": 5, "duration_days": 3, "placement": "sponsored",
    }


def _restore_marketplace_setting(db, original_value):
    if original_value is None:
        setting = db.session.get(SiteSetting, "marketplace_payments_enabled")
        if setting is not None:
            db.session.delete(setting)
    else:
        SiteSetting.set_value("marketplace_payments_enabled", original_value)
    db.session.commit()


@pytest.mark.parametrize("entered,stored", [
    ("kimbela.com", "https://kimbela.com"),
    ("https://kimbela.com", "https://kimbela.com"),
    ("http://kimbela.com", "http://kimbela.com"),
    ("http://127.0.0.1/offer", "http://127.0.0.1/offer"),
    ("https://[2001:db8::1]/offer", "https://[2001:db8::1]/offer"),
])
def test_public_campaign_stores_normalized_destination(client, db, entered, stored):
    response = client.post("/public/create-campaign", json={
        **_campaign_data(entered),
        "contact_name": "Test Advertiser",
        "contact_email": f"ad-{uuid.uuid4().hex}@example.test",
    })
    assert response.status_code == 200, response.get_json()
    campaign = db.session.get(AdCampaign, response.get_json()["campaign_id"])
    assert campaign.target_url == stored
    assert campaign.payment_status == "pending"
    assert response.get_json()["checkout_token"]


@pytest.mark.parametrize("entered,stored", [
    ("kimbela.com", "https://kimbela.com"),
    ("https://kimbela.com", "https://kimbela.com"),
    ("http://kimbela.com", "http://kimbela.com"),
    ("http://127.0.0.1/offer", "http://127.0.0.1/offer"),
    ("https://[2001:db8::1]/offer", "https://[2001:db8::1]/offer"),
])
def test_authenticated_campaign_stores_normalized_destination(
    client, db, user, entered, stored
):
    response = client.post("/login", data={
        "email": user.email, "password": "StrongPassw0rd!",
    })
    assert response.status_code in {200, 302}
    created = client.post("/create-campaign", json=_campaign_data(entered))
    assert created.status_code == 200, created.get_json()
    campaign = db.session.get(AdCampaign, created.get_json()["campaign_id"])
    assert campaign.user_id == user.id
    assert campaign.target_url == stored
    assert campaign.payment_status == "pending"


@pytest.mark.parametrize("entered", [
    "javascript:alert(1)", "data:text/html,x", "ftp://kimbela.com",
    "http:kimbela.com", "//kimbela.com", "kimbela.com bad",
    " kimbela.com", "kimbela.com\\evil", "kimbela..com",
    "https://user@kimbela.com", "https://@kimbela.com",
    "https://kimbela..com", "https://kimbela.com:abc",
    "localhost", "http://localhost", "https://intranet",
    "127.0.0.1", "[::1]", "http://999.999.999.999",
    "https://[not:ipv6]", "https://kimbela.com:",
])
def test_invalid_destination_is_rejected_by_both_create_routes(client, db, user, entered):
    assert normalize_destination_url(entered) is None
    initial_count = AdCampaign.query.count()
    guest = client.post("/public/create-campaign", json={
        **_campaign_data(entered),
        "contact_name": "Test Advertiser",
        "contact_email": f"ad-{uuid.uuid4().hex}@example.test",
    })
    assert guest.status_code == 400
    assert AdCampaign.query.count() == initial_count

    client.post("/login", data={"email": user.email, "password": "StrongPassw0rd!"})
    member = client.post("/create-campaign", json=_campaign_data(entered))
    assert member.status_code == 400
    assert AdCampaign.query.count() == initial_count


def test_authenticated_preview_free_checkout_still_requires_review(
    client, app, db, user, monkeypatch, request
):
    original_setting = db.session.get(SiteSetting, "marketplace_payments_enabled")
    original_value = original_setting.value if original_setting is not None else None
    request.addfinalizer(lambda: _restore_marketplace_setting(db, original_value))
    monkeypatch.setitem(app.config, "PREVIEW_FREE_CHECKOUT_ALLOWED", True)
    user.is_super_admin = True
    db.session.commit()
    client.post("/login", data={"email": user.email, "password": "StrongPassw0rd!"})
    toggle = client.post("/admin/settings/marketplace-payments", json={"enabled": False})
    assert toggle.status_code == 200, toggle.get_json()
    assert toggle.get_json()["enabled"] is False
    user.is_super_admin = False
    db.session.commit()
    def provider_should_not_be_called(*args, **kwargs):
        pytest.fail("Provider called in preview free mode")

    monkeypatch.setattr(
        AdCampaignPaymentService, "create_ad_campaign_payment",
        provider_should_not_be_called,
    )
    try:
        created = client.post("/create-campaign", json=_campaign_data("kimbela.com"))
        assert created.status_code == 200, created.get_json()
        campaign_id = created.get_json()["campaign_id"]
        campaign = db.session.get(AdCampaign, campaign_id)
        assert campaign.payment_status == "pending"
        assert campaign.target_url == "https://kimbela.com"

        checkout = client.post("/initiate-payment", json={"campaign_id": campaign_id})
        assert checkout.status_code == 200, checkout.get_json()
        assert checkout.get_json()["free_preview"] is True
        assert campaign.payment_status == "preview_free"
        assert campaign.status == "in_review"
        assert PaymentTransaction.query.filter_by(campaign_id=campaign_id).count() == 0
        assert client.post("/initiate-payment", json={"campaign_id": campaign_id}).status_code == 400
    finally:
        _restore_marketplace_setting(db, original_value)


def test_authenticated_checkout_uses_existing_paid_path_outside_preview(
    client, app, db, user, monkeypatch, request
):
    original_setting = db.session.get(SiteSetting, "marketplace_payments_enabled")
    original_value = original_setting.value if original_setting is not None else None
    request.addfinalizer(lambda: _restore_marketplace_setting(db, original_value))
    monkeypatch.setitem(app.config, "PREVIEW_FREE_CHECKOUT_ALLOWED", False)
    SiteSetting.set_value("marketplace_payments_enabled", "0")
    db.session.commit()
    client.post("/login", data={"email": user.email, "password": "StrongPassw0rd!"})
    created = client.post("/create-campaign", json=_campaign_data("kimbela.com"))
    assert created.status_code == 200, created.get_json()
    campaign_id = created.get_json()["campaign_id"]
    calls = []

    def fake_checkout(_service, user, campaign, currency, gateway):
        calls.append((user.id, campaign.id, currency, gateway))
        return {"success": True, "payment_url": "https://payments.example.test/checkout"}

    monkeypatch.setattr(AdCampaignPaymentService, "create_ad_campaign_payment", fake_checkout)
    try:
        response = client.post("/initiate-payment", json={"campaign_id": campaign_id})
        assert response.status_code == 200, response.get_json()
        assert response.get_json()["payment_url"] == "https://payments.example.test/checkout"
        assert calls == [(user.id, campaign_id, "USD", "flutterwave")]
        campaign = db.session.get(AdCampaign, campaign_id)
        assert campaign.payment_status == "pending"
        assert campaign.target_url == "https://kimbela.com"
    finally:
        _restore_marketplace_setting(db, original_value)
