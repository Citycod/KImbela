import json
import secrets
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from flask import current_app, url_for
from sqlalchemy import func

from extensions import db
from models import PaymentTransaction
from time_utils import utcnow

from .payment_service import BasePaymentService
from .pricing import MATCHMAKING_ACCESS_PRICE_USD, format_usd


MATCHMAKING_ACCESS_DAYS = 30
MATCHMAKING_ACCESS_PRODUCT_KEY = "find_your_match"

# These persisted identifiers deliberately retain their existing values so
# already-paid Browse users keep the rest of their entitlement after the UX
# rename to Find Your Match.
MATCHMAKING_ACCESS_TRANSACTION_TYPE = "matchmaking_browse"
MATCHMAKING_ACCESS_REFERENCE_PREFIX = "KIMBELA_BROWSE_"

# Backwards-compatible imports for existing payment and test call sites.
BROWSE_ACCESS_PRICE_USD = MATCHMAKING_ACCESS_PRICE_USD
BROWSE_ACCESS_DAYS = MATCHMAKING_ACCESS_DAYS
BROWSE_TRANSACTION_TYPE = MATCHMAKING_ACCESS_TRANSACTION_TYPE
BROWSE_REFERENCE_PREFIX = MATCHMAKING_ACCESS_REFERENCE_PREFIX


def find_browse_payment(tx_ref):
    if not tx_ref:
        return None
    return PaymentTransaction.query.filter_by(
        gateway_reference=tx_ref,
        transaction_type=BROWSE_TRANSACTION_TYPE,
    ).first()


def get_matchmaking_access_status(user_id, now=None):
    now = now or utcnow()
    from .preview_free_mode import preview_free_mode
    statuses = ["completed", "preview_free"] if preview_free_mode() else ["completed"]
    transaction = (
        PaymentTransaction.query.filter(
            PaymentTransaction.user_id == user_id,
            PaymentTransaction.transaction_type == BROWSE_TRANSACTION_TYPE,
            PaymentTransaction.status.in_(statuses),
        )
        .order_by(PaymentTransaction.updated_at.desc(), PaymentTransaction.id.desc())
        .first()
    )
    if not transaction:
        return {"active": False, "expires_at": None, "transaction": None}

    completed_at = transaction.updated_at or transaction.created_at
    expires_at = completed_at + timedelta(days=BROWSE_ACCESS_DAYS)
    return {
        "active": expires_at > now,
        "expires_at": expires_at,
        "transaction": transaction,
    }


def has_matchmaking_access(user_or_id, now=None):
    """Canonical access check shared by Find Your Match and See Everyone."""
    user_id = getattr(user_or_id, "id", user_or_id)
    return get_matchmaking_access_status(user_id, now=now)["active"]


def get_matchmaking_access_map(user_ids, now=None):
    """Return bounded access state for an admin page of users in one query."""
    now = now or utcnow()
    user_ids = list(dict.fromkeys(int(user_id) for user_id in user_ids))
    states = {
        user_id: {"active": False, "expires_at": None}
        for user_id in user_ids
    }
    if not user_ids:
        return states

    from .preview_free_mode import preview_free_mode
    statuses = ["completed", "preview_free"] if preview_free_mode() else ["completed"]

    completed_at = func.max(
        func.coalesce(PaymentTransaction.updated_at, PaymentTransaction.created_at)
    )
    rows = (
        db.session.query(PaymentTransaction.user_id, completed_at.label("completed_at"))
        .filter(
            PaymentTransaction.user_id.in_(user_ids),
            PaymentTransaction.transaction_type == MATCHMAKING_ACCESS_TRANSACTION_TYPE,
            PaymentTransaction.status.in_(statuses),
        )
        .group_by(PaymentTransaction.user_id)
        .all()
    )
    for user_id, paid_at in rows:
        expires_at = paid_at + timedelta(days=MATCHMAKING_ACCESS_DAYS)
        states[user_id] = {
            "active": expires_at > now,
            "expires_at": expires_at,
        }
    return states


def get_browse_access_status(user_id, now=None):
    """Compatibility wrapper for the original Browse entitlement name."""
    return get_matchmaking_access_status(user_id, now=now)


def complete_browse_payment(transaction, verification_data):
    if not transaction or transaction.transaction_type != BROWSE_TRANSACTION_TYPE:
        return False
    if transaction.status == "completed":
        return True

    try:
        initiation = json.loads(transaction.gateway_metadata or "{}")
    except (TypeError, ValueError):
        initiation = {}

    expected_currency = initiation.get("expected_checkout_currency")
    expected_amount = initiation.get("expected_checkout_amount")
    expected_product = initiation.get("expected_product")
    actual_currency = str(verification_data.get("currency") or "").upper()
    actual_reference = verification_data.get("tx_ref")

    try:
        expected_amount = Decimal(str(expected_amount))
        actual_amount = Decimal(str(verification_data.get("amount")))
    except (InvalidOperation, TypeError, ValueError):
        current_app.logger.error(
            "Browse payment %s has invalid verified amount data",
            transaction.gateway_reference,
        )
        return False

    if (
        not expected_amount.is_finite()
        or expected_amount <= 0
        or not actual_amount.is_finite()
    ):
        return False
    recorded_currency = str(transaction.currency or "").upper()
    recorded_amount = Decimal(str(transaction.amount)).quantize(Decimal("0.01"))
    legacy_ngn_checkout = (
        recorded_currency == "USD"
        and recorded_amount == BROWSE_ACCESS_PRICE_USD
        and expected_currency == "NGN"
    )
    if not legacy_ngn_checkout and (
        recorded_currency != expected_currency or recorded_amount != expected_amount
    ):
        return False
    if not actual_reference or actual_reference != transaction.gateway_reference:
        return False
    if not expected_currency or actual_currency != expected_currency:
        return False
    if actual_amount != expected_amount:
        return False

    provider_meta = verification_data.get("meta") or {}
    if not isinstance(provider_meta, dict):
        return False
    if str(provider_meta.get("user_id")) != str(transaction.user_id):
        return False
    if provider_meta.get("transaction_type") != BROWSE_TRANSACTION_TYPE:
        return False
    if provider_meta.get("product") != expected_product:
        return False
    if expected_product != MATCHMAKING_ACCESS_PRODUCT_KEY:
        return False
    if str(provider_meta.get("access_days")) != str(BROWSE_ACCESS_DAYS):
        return False

    transaction.status = "completed"
    transaction.gateway_status = str(
        verification_data.get("status") or "successful"
    ).lower()
    transaction.gateway_payment_id = str(
        verification_data.get("id") or transaction.gateway_payment_id or ""
    )
    transaction.gateway_metadata = json.dumps(
        {
            "expected_checkout_amount": str(expected_amount),
            "expected_checkout_currency": expected_currency,
            "access_days": BROWSE_ACCESS_DAYS,
            "verification": verification_data,
        },
        default=str,
    )
    transaction.updated_at = utcnow()
    db.session.commit()
    return True


def record_browse_payment_status(transaction, verification_data, status):
    if not transaction:
        return False
    if transaction.status == "completed":
        return True

    normalized_status = (status or "failed").strip().lower()
    transaction.status = (
        "pending" if normalized_status in {"pending", "processing"} else "failed"
    )
    transaction.gateway_status = normalized_status
    transaction.gateway_payment_id = str(
        verification_data.get("id") or transaction.gateway_payment_id or ""
    )
    transaction.updated_at = utcnow()
    db.session.commit()
    return True


class BrowseAccessPaymentService(BasePaymentService):
    def create_payment(self, user):
        access = get_matchmaking_access_status(user.id)
        if access["active"]:
            return {
                "success": True,
                "already_active": True,
                "redirect_url": url_for("match.view_requests"),
                "expires_at": access["expires_at"].isoformat(),
            }

        from .preview_free_mode import preview_free_mode
        if preview_free_mode():
            transaction = PaymentTransaction(
                user_id=user.id, amount=0, currency="USD", gateway="preview_free",
                gateway_reference=f"PREVIEW_BROWSE_{user.id}_{secrets.token_hex(8)}",
                gateway_status="preview_free", status="preview_free",
                transaction_type=BROWSE_TRANSACTION_TYPE,
                description="Free preview Find Your Match access",
            )
            db.session.add(transaction)
            db.session.commit()
            return {"success": True, "free_preview": True,
                    "redirect_url": url_for("match.view_requests"),
                    "expires_at": (transaction.updated_at + timedelta(days=BROWSE_ACCESS_DAYS)).isoformat()}

        try:
            from .pricing import checkout_amount_from_usd
            checkout_amount, checkout_currency = checkout_amount_from_usd(
                BROWSE_ACCESS_PRICE_USD, user,
                lambda: self.get_ngn_rate("USD_TO_NGN_RATE", "1600"),
            )
        except ValueError:
            return {"success": False, "error": "Payment exchange rate is unavailable"}
        tx_ref = (
            f"{BROWSE_REFERENCE_PREFIX}{user.id}_{secrets.token_hex(8).upper()}"
        )
        payment_data = {
            "tx_ref": tx_ref,
            "amount": str(checkout_amount),
            "currency": checkout_currency,
            "redirect_url": url_for("match.browse_payment_callback", _external=True),
            "payment_options": "card" if checkout_currency == "USD" else "card,banktransfer,ussd",
            "customer": {
                "email": user.email,
                "name": user.full_name or user.first_name or user.email.split("@")[0],
            },
            "meta": {
                "user_id": user.id,
                "transaction_type": BROWSE_TRANSACTION_TYPE,
                "access_days": BROWSE_ACCESS_DAYS,
                "product": MATCHMAKING_ACCESS_PRODUCT_KEY,
            },
            "customizations": {
                "title": "Kimbela Find Your Match",
                "description": (
                    f"${format_usd(MATCHMAKING_ACCESS_PRICE_USD)} USD for "
                    "30 days of Find Your Match access"
                ),
            },
        }
        if getattr(user, "phone_number", None):
            payment_data["customer"]["phone_number"] = user.phone_number

        try:
            response = self._http_request(
                "POST",
                f"{self.flutterwave_base_url}/payments",
                headers={
                    "Authorization": f"Bearer {self.flutterwave_secret_key}",
                    "Content-Type": "application/json",
                },
                json=payment_data,
                timeout=30,
            )
            if response.status_code != 200:
                return {"success": False, "error": "Payment provider rejected the request"}

            result = response.json()
            if result.get("status") != "success" or not result.get("data", {}).get("link"):
                return {"success": False, "error": "Payment checkout could not be created"}

            transaction = PaymentTransaction(
                user_id=user.id,
                amount=float(checkout_amount),
                currency=checkout_currency,
                gateway="flutterwave",
                gateway_reference=tx_ref,
                gateway_payment_id=str(result["data"].get("id") or ""),
                gateway_status="initiated",
                status="pending",
                transaction_type=BROWSE_TRANSACTION_TYPE,
                description=(
                    f"${format_usd(MATCHMAKING_ACCESS_PRICE_USD)} "
                    "Find Your Match access for 30 days"
                ),
                gateway_metadata=json.dumps(
                    {
                        "expected_checkout_amount": str(checkout_amount),
                        "expected_checkout_currency": checkout_currency,
                        "expected_product": MATCHMAKING_ACCESS_PRODUCT_KEY,
                        "access_days": BROWSE_ACCESS_DAYS,
                    }
                ),
            )
            db.session.add(transaction)
            db.session.commit()
            return {
                "success": True,
                "payment_url": result["data"]["link"],
                "payment_id": transaction.id,
                "gateway_reference": tx_ref,
            }
        except Exception as exc:
            db.session.rollback()
            current_app.logger.exception("Browse payment initiation failed: %s", exc)
            return {"success": False, "error": "Unable to start payment"}
