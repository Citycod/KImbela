from decimal import Decimal, InvalidOperation


# Kimbela currently prices both matchmaking products at the same fixed USD
# amount. Keep the product-specific names so call sites remain explicit while
# deriving them from one authoritative value.
MATCHMAKING_PRODUCT_PRICE_USD = Decimal("3.00")
MATCHMAKING_ACCESS_PRICE_USD = MATCHMAKING_PRODUCT_PRICE_USD
PROFILE_BOOST_PRICE_USD = MATCHMAKING_PRODUCT_PRICE_USD


def checkout_currency_for_user(user):
    """Only a saved Nigerian country selects NGN; clients cannot choose currency."""
    return "NGN" if str(getattr(user, "country", "") or "").strip().casefold() == "nigeria" else "USD"


def checkout_amount_from_usd(usd_amount, user, rate_provider):
    amount = Decimal(str(usd_amount)).quantize(Decimal("0.01"))
    currency = checkout_currency_for_user(user)
    if currency == "USD":
        return amount, currency
    try:
        rate = Decimal(str(rate_provider()))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Payment exchange rate is unavailable")
    if not rate.is_finite() or rate <= 0:
        raise ValueError("Payment exchange rate is unavailable")
    return (amount * rate).quantize(Decimal("0.01")), currency


def format_usd(amount):
    """Return a stable two-decimal display value without using float math."""
    return format(Decimal(amount).quantize(Decimal("0.01")), ".2f")
