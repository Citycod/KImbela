"""Explicitly gated free checkout mode for local and preview testing."""

from flask import current_app
from models import SiteSetting


def preview_checkout_available():
    """Never enable test checkout solely because a database setting says so."""
    if not current_app.config.get("PREVIEW_FREE_CHECKOUT_ALLOWED", False):
        return False
    return current_app.config.get("TESTING", False) or current_app.config.get("KIMBELA_DEPLOYMENT_ROLE") in {"local", "preview"}


def preview_free_mode():
    if not preview_checkout_available():
        return False
    return str(SiteSetting.get_value("marketplace_payments_enabled") or "0").lower() not in {"1", "true", "yes", "on"}
