import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text

from models import AdCampaign, PaymentTransaction
from payments.payment_service import BasePaymentService
from payments.payment_service_ad import AdCampaignPaymentService
from time_utils import utcnow


def create_payment(db, user, amount=2400000):
    campaign = AdCampaign(
        user_id=user.id, title="Phase 1 ad", budget=1500,
        daily_budget=50, duration_days=30, placement="dashboard-top",
    )
    db.session.add(campaign)
    db.session.flush()
    reference = f"KIMBELA_AD_{campaign.id}_{uuid.uuid4().hex[:8]}"
    transaction = PaymentTransaction(
        user_id=user.id, campaign_id=campaign.id, amount=amount,
        currency="NGN", gateway="flutterwave", gateway_reference=reference,
        status="pending", transaction_type="ad_campaign",
    )
    db.session.add(transaction)
    db.session.commit()
    return campaign, transaction


def verified(monkeypatch, reference, amount=2400000, **overrides):
    data = {"id": uuid.uuid4().int % 1000000000, "status": "successful", "tx_ref": reference,
            "amount": amount, "currency": "NGN", **overrides}
    monkeypatch.setattr(
        BasePaymentService, "resolve_flutterwave_verification",
        lambda *args, **kwargs: {"success": True, "verified_status": "successful", "data": data},
    )


@pytest.fixture(autouse=True)
def suppress_email(monkeypatch):
    monkeypatch.setattr(AdCampaignPaymentService, "send_ad_payment_success_email", lambda *args: True)


@pytest.mark.parametrize("overrides", [
    {"tx_ref": "OTHER"}, {"amount": 100}, {"currency": "USD"},
    {"status": "pending"},
])
def test_mismatched_verification_never_activates(db, user, monkeypatch, overrides):
    campaign, transaction = create_payment(db, user)
    verified(monkeypatch, transaction.gateway_reference, **overrides)
    assert not AdCampaignPaymentService().handle_ad_payment_success(transaction.id, {"id": 981234})
    db.session.refresh(campaign)
    assert campaign.payment_status != "paid"


def test_repeated_callback_does_not_restart_expired_ad(db, user, monkeypatch):
    campaign, transaction = create_payment(db, user)
    verified(monkeypatch, transaction.gateway_reference)
    service = AdCampaignPaymentService()
    assert service.handle_ad_payment_success(transaction.id, {"id": 981234})
    campaign.status = "expired"
    campaign.end_date = utcnow() - timedelta(days=1)
    db.session.commit()
    old_end = campaign.end_date
    assert service.handle_ad_payment_success(transaction.id, {"id": 981234})
    db.session.refresh(campaign)
    assert campaign.status == "expired" and campaign.end_date == old_end


def test_completed_in_other_connection_refreshes_stale_transaction_and_campaign(db, user):
    campaign, transaction = create_payment(db, user)
    transaction_id, campaign_id = transaction.id, campaign.id
    # Keep both instances in this request's identity map while another connection
    # processes the same payment.
    assert db.session.get(PaymentTransaction, transaction_id).status == "pending"
    assert db.session.get(AdCampaign, campaign_id).payment_status != "paid"
    with db.engine.begin() as connection:
        connection.execute(text(
            "UPDATE payment_transactions SET status='completed', gateway_metadata='{}' WHERE id=:id"
        ), {"id": transaction_id})
        connection.execute(text(
            "UPDATE ad_campaigns SET payment_status='paid', status='active' WHERE id=:id"
        ), {"id": campaign_id})
    assert AdCampaignPaymentService().handle_ad_payment_success(transaction_id, {"id": 1})
    db.session.refresh(transaction)
    db.session.refresh(campaign)
    assert transaction.status == "completed"
    assert campaign.payment_status == "paid"
    assert "refund_due" not in json.loads(transaction.gateway_metadata or "{}")


def test_second_payment_flags_refund_without_resetting_dates(db, user, monkeypatch):
    campaign, first = create_payment(db, user)
    verified(monkeypatch, first.gateway_reference)
    service = AdCampaignPaymentService()
    assert service.handle_ad_payment_success(first.id, {"id": 981234})
    start, end = campaign.start_date, campaign.end_date
    second = PaymentTransaction(
        user_id=user.id, campaign_id=campaign.id, amount=2400000,
        currency="NGN", gateway="flutterwave", gateway_reference="KIMBELA_AD_SECOND_" + uuid.uuid4().hex[:8],
        status="pending", transaction_type="ad_campaign",
    )
    db.session.add(second)
    db.session.commit()
    verified(monkeypatch, second.gateway_reference)
    assert service.handle_ad_payment_success(second.id, {"id": 981235})
    db.session.refresh(campaign)
    assert (campaign.start_date, campaign.end_date) == (start, end)
    assert json.loads(second.gateway_metadata)["refund_due"] is True


def test_failure_does_not_downgrade_paid_campaign(db, user, monkeypatch):
    campaign, transaction = create_payment(db, user)
    verified(monkeypatch, transaction.gateway_reference)
    service = AdCampaignPaymentService()
    assert service.handle_ad_payment_success(transaction.id, {"id": 981234})
    assert service.handle_ad_payment_failure(transaction.id, {"status": "failed"})
    db.session.refresh(campaign)
    assert transaction.status == "completed" and campaign.payment_status == "paid"


def test_provider_id_cannot_pay_two_campaigns(db, user, monkeypatch):
    first_campaign, first = create_payment(db, user)
    verified(monkeypatch, first.gateway_reference, id=uuid.uuid4().int % 1000000000)
    service = AdCampaignPaymentService()
    assert service.handle_ad_payment_success(first.id, {"id": 1})
    second_campaign, second = create_payment(db, user)
    verified(monkeypatch, second.gateway_reference, id=int(first.gateway_payment_id))
    assert not service.handle_ad_payment_success(second.id, {"id": 1})
    db.session.refresh(second_campaign)
    assert second_campaign.payment_status != "paid"


def test_public_contact_metadata_survives_activation(db, user, monkeypatch):
    campaign, transaction = create_payment(db, user)
    transaction.gateway_metadata = json.dumps({"public_contact": {"email": "buyer@example.test"}})
    db.session.commit()
    verified(monkeypatch, transaction.gateway_reference)
    assert AdCampaignPaymentService().handle_ad_payment_success(transaction.id, {"id": 1})
    assert json.loads(transaction.gateway_metadata)["public_contact"]["email"] == "buyer@example.test"


def test_webhook_without_secret_is_unavailable(client, app, monkeypatch):
    monkeypatch.setitem(app.config, "FLUTTERWAVE_WEBHOOK_HASH", "")
    monkeypatch.setenv("FLW_WEBHOOK_HASH", "")
    response = client.post("/flutterwave/webhook", json={"event": "charge.completed", "data": {}})
    assert response.status_code == 503


def test_webhook_cannot_use_payload_when_verification_fails(client, app, db, user, monkeypatch):
    campaign, transaction = create_payment(db, user)
    monkeypatch.setitem(app.config, "FLUTTERWAVE_WEBHOOK_HASH", "test-hash")
    monkeypatch.setattr(
        BasePaymentService, "resolve_flutterwave_verification",
        lambda *args, **kwargs: {"success": False, "data": {}, "verified_status": ""},
    )
    response = client.post(
        "/flutterwave/webhook", headers={"verif-hash": "test-hash"},
        json={"event": "charge.completed", "data": {
            "tx_ref": transaction.gateway_reference, "id": 123, "status": "successful",
        }},
    )
    db.session.refresh(campaign)
    assert response.status_code == 400 and campaign.payment_status != "paid"


def test_callback_rejects_different_verified_reference(client, db, user, monkeypatch):
    campaign, transaction = create_payment(db, user)
    verified(monkeypatch, transaction.gateway_reference, tx_ref="OTHER")
    client.get(f"/payment-callback?tx_ref={transaction.gateway_reference}&transaction_id=1")
    db.session.refresh(campaign)
    assert campaign.payment_status != "paid"


def test_owner_repair_route_is_removed(app):
    assert not any("fix-campaign-status" in rule.rule for rule in app.url_map.iter_rules())


def test_audit_reports_mismatched_paid_transaction_without_mutating(app, db, user, monkeypatch, capsys):
    from scripts import audit_ad_payments

    campaign, transaction = create_payment(db, user)
    campaign.payment_status = "paid"
    transaction.status = "completed"
    transaction.gateway_metadata = json.dumps({"verification": {
        "tx_ref": "OTHER", "amount": 1, "currency": "USD",
    }})
    db.session.commit()
    monkeypatch.setattr(audit_ad_payments, "app", app)
    audit_ad_payments.audit()
    output = capsys.readouterr().out
    assert f"campaign={campaign.id} transaction={transaction.id}" in output
    assert "reference_mismatch, currency_mismatch, amount_mismatch".replace(", ", ",") in output
    assert transaction.status == "completed" and campaign.payment_status == "paid"
