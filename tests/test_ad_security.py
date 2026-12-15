import uuid
from datetime import timedelta

import pytest

from models import AdCampaign, PaymentTransaction, User
from payments.payment_service import BasePaymentService
from payments.payment_service_ad import AdCampaignPaymentService
from time_utils import utcnow

AMOUNT = 2400000


@pytest.fixture(autouse=True)
def no_email(monkeypatch):
    monkeypatch.setattr(
        AdCampaignPaymentService, "send_ad_payment_success_email", lambda *a: True
    )


def make(db):
    user = User(
        first_name="A", last_name="B", email=f"{uuid.uuid4().hex}@t.co",
        password_hash="x", city="Lagos", country="Nigeria", state="Lagos",
        gender="male", phone_number="1", dob=utcnow().date().replace(year=1980, day=1),
    )
    db.session.add(user)
    db.session.commit()
    campaign = AdCampaign(
        user_id=user.id, title="t", budget=1500, daily_budget=50, duration_days=30,
        placement="dashboard-top", image="x",
    )
    db.session.add(campaign)
    db.session.commit()
    ref = f"KIMBELA_AD_{campaign.id}_{uuid.uuid4().hex[:8]}"
    db.session.add(PaymentTransaction(
        user_id=user.id, campaign_id=campaign.id, amount=AMOUNT, currency="NGN",
        gateway="flutterwave", gateway_reference=ref, gateway_payment_id="",
        status="pending", transaction_type="ad_campaign",
    ))
    db.session.commit()
    return campaign.id, ref


def gateway(monkeypatch, **data):
    result = {"success": True, "data": {"id": 1, "status": "successful", **data}}
    for name in ("verify_flutterwave_payment", "verify_flutterwave_payment_by_reference"):
        monkeypatch.setattr(BasePaymentService, name, lambda *a, _r=result: _r)


def load(db, campaign_id):
    db.session.expire_all()
    return db.session.get(AdCampaign, campaign_id)


@pytest.mark.parametrize("override", [
    {"tx_ref": "OTHER"}, {"amount": 100}, {"currency": "USD"},
])
def test_mismatched_payment_does_not_activate(client, db, monkeypatch, override):
    cid, ref = make(db)
    gateway(monkeypatch, **{"tx_ref": ref, "amount": AMOUNT, "currency": "NGN", **override})
    client.get(f"/payment-callback?tx_ref={ref}&transaction_id=1")
    assert load(db, cid).payment_status != "paid"


def test_valid_payment_is_applied_once(client, db, monkeypatch):
    monkeypatch.delenv("AD_VIEWS_PER_USD", raising=False)
    cid, ref = make(db)
    gateway(monkeypatch, tx_ref=ref, amount=AMOUNT, currency="NGN")
    url = f"/payment-callback?tx_ref={ref}&transaction_id=1"
    client.get(url)
    campaign = load(db, cid)
    assert campaign.payment_status == "paid"
    assert campaign.impressions_purchased is None
    campaign.status = "expired"
    campaign.end_date = utcnow() - timedelta(days=1)
    db.session.commit()
    ended = load(db, cid).end_date
    client.get(url)
    assert load(db, cid).status == "expired"
    assert load(db, cid).end_date == ended


def test_paid_campaign_receives_fixed_view_allowance(client, db, monkeypatch):
    monkeypatch.setenv("AD_VIEWS_PER_USD", "240")
    cid, ref = make(db)
    gateway(
        monkeypatch,
        tx_ref=ref,
        amount=AMOUNT,
        currency="NGN",
        id=uuid.uuid4().int % 100000000,
    )

    client.get(f"/payment-callback?tx_ref={ref}&transaction_id=1")

    campaign = load(db, cid)
    assert campaign.payment_status == "paid"
    assert campaign.impressions_purchased == 1500 * 240


@pytest.mark.parametrize("configured_hash", ["", "s3cret"])
def test_unverified_webhook_does_not_activate(app, client, db, monkeypatch, configured_hash):
    cid, ref = make(db)
    monkeypatch.setenv("FLW_WEBHOOK_HASH", configured_hash)
    monkeypatch.setitem(app.config, "FLUTTERWAVE_WEBHOOK_HASH", configured_hash)
    failed = {"success": False, "error": "HTTP 400", "data": {}}
    for name in ("verify_flutterwave_payment", "verify_flutterwave_payment_by_reference"):
        monkeypatch.setattr(BasePaymentService, name, lambda *a: failed)
    client.post(
        "/flutterwave/webhook",
        headers={"verif-hash": configured_hash},
        json={"event": "charge.completed",
              "data": {"tx_ref": ref, "id": 999, "status": "successful"}},
    )
    assert load(db, cid).payment_status != "paid"


def test_public_payment_needs_checkout_token(client, db, monkeypatch):
    cid, _ = make(db)
    started = []
    monkeypatch.setattr(
        AdCampaignPaymentService, "create_ad_campaign_payment",
        lambda *a, **k: started.append(1) or {"success": True, "payment_url": "u"},
    )
    response = client.post("/public/initiate-payment", json={"campaign_id": cid})
    assert response.status_code == 403
    assert not started


def test_anonymous_click_is_not_counted(client, db):
    cid, _ = make(db)
    client.post(f"/api/ads/{cid}/click")
    assert load(db, cid).clicks == 0


def test_repair_route_is_gone(app):
    assert not [r for r in app.url_map.iter_rules() if "fix-campaign-status" in r.rule]


def test_legacy_ad_feed_and_tracking_routes_are_gone(app):
    rules = {rule.rule for rule in app.url_map.iter_rules()}
    assert "/ads/active" not in rules
    assert "/ads/track/impression/<int:ad_id>" not in rules
    assert "/ads/track/click/<int:ad_id>" not in rules
    assert "/api/ads/<int:ad_id>/impression" in rules
    assert "/api/ads/<int:ad_id>/click" in rules
