"""Tests use dummy Flutterwave keys without changing production validation."""

import pytest


def test_app_fixture_uses_only_dummy_flutterwave_keys(app, monkeypatch):
    from payments.payment_service import MatchmakingPaymentService

    service = MatchmakingPaymentService()
    assert service.flutterwave_public_key == "FLWPUBK_TEST-pytest-only"
    assert service.flutterwave_secret_key == "FLWSECK_TEST-pytest-only"

    monkeypatch.delenv("FLW_SECRET_KEY")
    with pytest.raises(ValueError, match="Flutterwave secret key is not configured"):
        MatchmakingPaymentService()
