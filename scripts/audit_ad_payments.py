"""Read-only audit of paid ad campaigns against stored Flutterwave verification data.

Run `python -m scripts.audit_ad_payments` from the repository root with the
application's database configuration. Outputs campaign/transaction IDs
and mismatch labels only; never prints payment metadata or credentials.
"""

import json
from decimal import Decimal, InvalidOperation

from app_config import app
from models import AdCampaign, PaymentTransaction


def same_amount(left, right):
    try:
        a = Decimal(str(left)).quantize(Decimal("0.01"))
        b = Decimal(str(right)).quantize(Decimal("0.01"))
        return a.is_finite() and b.is_finite() and a == b
    except (InvalidOperation, TypeError, ValueError):
        return False


def audit():
    with app.app_context():
        campaigns = AdCampaign.query.filter_by(payment_status="paid").all()
        findings = 0
        for campaign in campaigns:
            transactions = PaymentTransaction.query.filter_by(
                campaign_id=campaign.id, status="completed", transaction_type="ad_campaign"
            ).all()
            if not transactions:
                print(f"campaign={campaign.id} transaction=none finding=no_completed_transaction")
                findings += 1
            for transaction in transactions:
                try:
                    metadata = json.loads(transaction.gateway_metadata or "{}")
                except (TypeError, ValueError):
                    metadata = {}
                verified = metadata.get("verification", metadata) if isinstance(metadata, dict) else {}
                if not isinstance(verified, dict):
                    verified = {}
                labels = []
                if not verified:
                    labels.append("missing_verification_metadata")
                else:
                    if verified.get("tx_ref") != transaction.gateway_reference:
                        labels.append("reference_mismatch")
                    if verified.get("currency") != transaction.currency:
                        labels.append("currency_mismatch")
                    if not same_amount(verified.get("amount"), transaction.amount):
                        labels.append("amount_mismatch")
                if labels:
                    print(f"campaign={campaign.id} transaction={transaction.id} finding={','.join(labels)}")
                    findings += 1
        print(f"paid_campaigns={len(campaigns)} findings={findings}")


if __name__ == "__main__":
    audit()
