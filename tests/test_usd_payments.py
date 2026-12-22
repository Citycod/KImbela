from decimal import Decimal

from models import AdCampaign, PaymentTransaction
from payments.payment_service import BasePaymentService
from payments.payment_service_ad import AdCampaignPaymentService
from payments.pricing import checkout_amount_from_usd, checkout_currency_for_user


class ProviderCheckout:
    status_code = 200
    text = ""

    def json(self):
        return {"status": "success", "data": {"id": "checkout-1", "link": "https://checkout.example.test/ad"}}


def test_country_pricing_uses_saved_country_not_client_input(user):
    assert checkout_currency_for_user(user) == "USD"
    assert checkout_amount_from_usd(Decimal("3.00"), user, lambda: 1600) == (Decimal("3.00"), "USD")
    user.country = "Nigeria"
    assert checkout_amount_from_usd(Decimal("3.00"), user, lambda: 1600) == (Decimal("4800.00"), "NGN")


def test_usd_ad_checkout_activates_and_rejects_ngn_payment(app, db, user, monkeypatch):
    monkeypatch.setattr(AdCampaignPaymentService, "_http_request", lambda *args, **kwargs: ProviderCheckout())
    monkeypatch.setattr(AdCampaignPaymentService, "send_ad_payment_success_email", lambda *args: True)
    campaign = AdCampaign(
        user_id=user.id, title="USD checkout", budget=12.5, daily_budget=12.5,
        duration_days=1, placement="sponsored", status="pending", payment_status="pending",
    )
    db.session.add(campaign)
    db.session.commit()
    with app.test_request_context(base_url="https://example.test"):
        result = AdCampaignPaymentService().create_ad_campaign_payment(user, campaign, "NGN", "flutterwave")
    assert result["success"] is True
    transaction = PaymentTransaction.query.filter_by(campaign_id=campaign.id).one()
    assert transaction.currency == "USD" and Decimal(str(transaction.amount)) == Decimal("12.5")

    proof = {"id": 884422, "status": "successful", "tx_ref": transaction.gateway_reference,
             "amount": 20000, "currency": "NGN"}
    monkeypatch.setattr(BasePaymentService, "resolve_flutterwave_verification",
                        lambda *args, **kwargs: {"success": True, "data": proof})
    service = AdCampaignPaymentService()
    assert not service.handle_ad_payment_success(transaction.id, proof)
    db.session.refresh(campaign)
    assert campaign.payment_status != "paid"

    proof.update({"amount": 12.5, "currency": "USD"})
    assert service.handle_ad_payment_success(transaction.id, proof)
    db.session.refresh(campaign)
    assert campaign.payment_status == "paid" and campaign.status == "in_review"
