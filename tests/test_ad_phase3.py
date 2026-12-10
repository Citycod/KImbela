"""Paid ad review and approval lifecycle."""

import uuid
from datetime import timedelta
from sqlalchemy import create_engine, inspect, text
from alembic.migration import MigrationContext
from alembic.operations import Operations

from models import AdCampaign, PaymentTransaction
from payments.payment_service import BasePaymentService
from payments.payment_service_ad import AdCampaignPaymentService


def make_paid_review(db, user):
    campaign = AdCampaign(
        user_id=user.id, title="Review me", budget=20, daily_budget=5,
        duration_days=4, placement="dashboard-top", status="in_review",
        payment_status="paid",
    )
    db.session.add(campaign)
    db.session.flush()
    transaction = PaymentTransaction(
        user_id=user.id, campaign_id=campaign.id, amount=32000,
        currency="NGN", gateway="flutterwave", gateway_reference=f"KIMBELA_AD_{uuid.uuid4().hex}",
        gateway_payment_id=uuid.uuid4().hex, status="completed", transaction_type="ad_campaign",
    )
    db.session.add(transaction)
    db.session.commit()
    return campaign, transaction


def login_admin(client, db, user):
    user.is_super_admin = True
    user.is_admin = True
    db.session.commit()
    with client.session_transaction() as session:
        session["_user_id"] = str(user.id)
        session["_fresh"] = True


def test_payment_enters_review_without_spending_campaign_days(db, user, monkeypatch):
    campaign = AdCampaign(user_id=user.id, title="New ad", budget=20, daily_budget=5, duration_days=4)
    db.session.add(campaign)
    db.session.flush()
    reference = f"KIMBELA_AD_{uuid.uuid4().hex}"
    transaction = PaymentTransaction(
        user_id=user.id, campaign_id=campaign.id, amount=32000, currency="NGN",
        gateway="flutterwave", gateway_reference=reference, status="pending", transaction_type="ad_campaign",
    )
    db.session.add(transaction)
    db.session.commit()
    result = {"success": True, "data": {"id": uuid.uuid4().int % 1000000000,
              "status": "successful", "tx_ref": reference, "amount": 32000, "currency": "NGN"}}
    monkeypatch.setattr(BasePaymentService, "resolve_flutterwave_verification", lambda *a, **k: result)
    monkeypatch.setattr(AdCampaignPaymentService, "send_ad_payment_success_email", lambda *a: True)
    assert AdCampaignPaymentService().handle_ad_payment_success(transaction.id, {"id": 1})
    db.session.refresh(campaign)
    assert campaign.status == "in_review" and campaign.payment_status == "paid"
    assert campaign.paid_at is not None and campaign.start_date is None and campaign.end_date is None


def test_super_admin_approval_starts_full_duration(client, db, user):
    campaign, _ = make_paid_review(db, user)
    login_admin(client, db, user)
    response = client.post(f"/admin/ad_campaigns/{campaign.id}/approve")
    db.session.refresh(campaign)
    assert response.status_code == 200
    assert campaign.status == "active" and campaign.reviewed_by == user.id
    assert campaign.end_date - campaign.start_date == timedelta(days=4)


def test_rejection_requires_reason_and_flags_manual_refund(client, db, user, monkeypatch):
    from email_utils import EmailService

    campaign, _ = make_paid_review(db, user)
    login_admin(client, db, user)
    sent = []
    monkeypatch.setattr(EmailService, "send_email", lambda **kwargs: sent.append(kwargs) or True)
    assert client.post(f"/admin/ad_campaigns/{campaign.id}/reject", json={}).status_code == 400
    response = client.post(f"/admin/ad_campaigns/{campaign.id}/reject", json={"reason": "Wrong size"})
    db.session.refresh(campaign)
    assert response.status_code == 200 and response.get_json()["refund_due"]
    assert campaign.status == "rejected" and campaign.rejection_reason == "Wrong size"
    assert sent and "Refund due" in sent[0]["html_content"]


def test_paid_campaign_delete_archives_and_keeps_transaction(client, db, user):
    campaign, transaction = make_paid_review(db, user)
    login_admin(client, db, user)
    response = client.post(f"/admin/ad_campaigns/{campaign.id}/delete")
    assert response.status_code == 200 and response.get_json()["archived"]
    db.session.refresh(campaign)
    assert campaign.status == "archived"
    assert db.session.get(PaymentTransaction, transaction.id) is not None


def test_editing_live_content_returns_ad_to_review(client, db, user):
    campaign, _ = make_paid_review(db, user)
    campaign.status = "active"
    db.session.commit()
    with client.session_transaction() as session:
        session["_user_id"] = str(user.id)
        session["_fresh"] = True
    response = client.post(f"/ad-campaigns/{campaign.id}/update", json={"title": "New title"})
    db.session.refresh(campaign)
    assert response.status_code == 200
    assert campaign.status == "in_review" and campaign.start_date is None and campaign.end_date is None


def test_review_migration_upgrade_and_downgrade(tmp_path, monkeypatch):
    from migrations.versions import e4a2b7c9d105_ad_campaign_review as migration

    engine = create_engine(f"sqlite:///{tmp_path / 'review.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE ad_campaigns (id INTEGER PRIMARY KEY, payment_status VARCHAR(20), start_date DATETIME)"))
        connection.execute(text("INSERT INTO ad_campaigns (id, payment_status, start_date) VALUES (1, 'paid', '2026-12-01')"))
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        migration.upgrade()
    added = {"paid_at", "reviewed_at", "reviewed_by", "rejection_reason"}
    assert added <= {col["name"] for col in inspect(engine).get_columns("ad_campaigns")}
    with engine.begin() as connection:
        assert connection.execute(text("SELECT paid_at FROM ad_campaigns WHERE id=1")).scalar() is not None
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        migration.downgrade()
    assert added.isdisjoint({col["name"] for col in inspect(engine).get_columns("ad_campaigns")})
