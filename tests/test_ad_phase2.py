"""Public checkout and input boundaries for ad campaigns."""

import io
import uuid

import pytest

from ads.security import safe_destination_url, safe_media_url, valid_destination_url
from payments.payment_service_ad import AdCampaignPaymentService


def payload(**changes):
    data = {
        "contact_name": "Guest Advertiser",
        "contact_email": f"{uuid.uuid4().hex}@example.test",
        "title": "Sample banner",
        "target_url": "https://example.test/offer",
        "image": "https://res.cloudinary.com/test-cloud/image/upload/banner.png",
        "daily_budget": 5,
        "duration_days": 7,
        "placement": "dashboard-top",
    }
    data.update(changes)
    return data


@pytest.fixture(autouse=True)
def cloud_name(app, monkeypatch):
    monkeypatch.setitem(app.config, "CLOUDINARY_CLOUD_NAME", "test-cloud")


@pytest.mark.parametrize("destination", ["javascript:alert(1)", "data:text/html,x", "//evil.test", "http://"])
def test_public_create_rejects_unsafe_destination(client, destination):
    response = client.post("/public/create-campaign", json=payload(target_url=destination))
    assert response.status_code == 400


@pytest.mark.parametrize("media", [
    "http://res.cloudinary.com/test-cloud/image/upload/x.png",
    "https://res.cloudinary.com/other-cloud/image/upload/x.png",
    "https://evil.test/test-cloud/image/upload/x.png",
])
def test_public_create_rejects_foreign_media(client, media):
    response = client.post("/public/create-campaign", json=payload(image=media))
    assert response.status_code == 400


@pytest.mark.parametrize("budget,days", [(float("nan"), 7), (float("inf"), 7), (51, 7), (5, 91)])
def test_public_create_rejects_budget_and_duration_outliers(client, budget, days):
    response = client.post("/public/create-campaign", json=payload(daily_budget=budget, duration_days=days))
    assert response.status_code == 400


def test_existing_account_requires_login(client, user):
    response = client.post("/public/create-campaign", json=payload(contact_email=user.email))
    assert response.status_code == 403


def test_public_checkout_requires_signed_token_for_same_campaign(client, monkeypatch):
    created = client.post("/public/create-campaign", json=payload()).get_json()
    assert created["success"] and created["checkout_token"]
    started = []
    monkeypatch.setattr(AdCampaignPaymentService, "create_ad_campaign_payment",
                        lambda *args, **kwargs: started.append(1) or {"success": True, "payment_url": "https://example.test/pay"})
    assert client.post("/public/initiate-payment", json={"campaign_id": created["campaign_id"]}).status_code == 403
    assert client.post("/public/initiate-payment", json={"campaign_id": created["campaign_id"], "checkout_token": "wrong"}).status_code == 403
    response = client.post("/public/initiate-payment", json={
        "campaign_id": created["campaign_id"], "checkout_token": created["checkout_token"],
    })
    assert response.status_code == 200 and len(started) == 1


def test_old_unsafe_urls_are_neutralized_on_render(app):
    assert not valid_destination_url("javascript:alert(1)")
    assert safe_destination_url("javascript:alert(1)") == "#"
    assert safe_media_url("https://evil.test/image.png") is None


def test_public_upload_rejects_mime_before_cloudinary(client):
    response = client.post("/public/dashboard-ads/dashboard-top/upload", data={
        "image": (io.BytesIO(b"bad"), "bad.svg", "image/svg+xml"),
    })
    assert response.status_code == 400
