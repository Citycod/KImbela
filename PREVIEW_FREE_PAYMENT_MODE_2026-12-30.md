# Preview free payment mode

Date: 30 December 2026

Branch: `release/ads-and-preview-fixes`

Status: implemented locally; not committed, pushed, or deployed

## Purpose

The super-admin payment-mode control now supports free testing of marketplace posting, ad campaigns, Find Your Match, and Boost Your Profile on local and preview installations. Paid mode uses the existing checkout paths. The matchmaking group remains hidden and receives no ads.

## How the control works

The control on the admin dashboard stores `marketplace_payments_enabled` in `SiteSetting`. In an allowed local or preview environment:

| Control state | Marketplace | Ad campaigns | Find Your Match | Boost Your Profile |
| --- | --- | --- | --- | --- |
| Free | Free posting | Free submission, then admin review | Free access grant | Free boost grant |
| Paid | Existing paid posting flow | Existing payment checkout | Existing payment checkout | Existing payment checkout |

The toggle is available only when both of these conditions hold:

1. `PREVIEW_FREE_CHECKOUT_ALLOWED=1` is set in the application environment.
2. `KIMBELA_DEPLOYMENT_ROLE` is `local` or `preview` (or Flask is running with `TESTING=True` for isolated tests).

Without that gate, the toggle endpoint returns 403. Production keeps its existing marketplace suspension and cannot issue free test grants through this control. These are environment variable **names and intended values**, not live configuration that has been checked on a server.

## Free grants and visibility

- **Ad campaigns:** A successful free checkout sets `payment_status=preview_free` and `status=in_review`. It does not create a payment transaction or call Flutterwave. A super-admin still has to approve the ad. The delivery and tracking code accepts an approved `preview_free` campaign only while preview free mode is active. Repeated checkout on the same free campaign is rejected.
- **Find Your Match:** The service creates a zero-amount `PaymentTransaction` with `status=preview_free`. The existing access checks accept that status only while preview free mode is active. An existing active grant is reused instead of creating another one.
- **Boost Your Profile:** The service creates a zero-amount `MatchmakingPayments` row with a distinct `preview_free` status and activates the request for its package duration. Profile and request queries accept the free status only while preview free mode is active. Repeated clicks reuse the grant without restarting its end date.
- **Marketplace:** The existing setting now controls the existing free or paid posting path on local and preview installations.

Switching to paid mode stops free test grants from qualifying for ad delivery or matchmaking access. It does not rewrite them as real payments. New purchases use the existing paid checkout flow.

## Files changed for this implementation

| Area | Files |
| --- | --- |
| Environment gate and admin control | `payments/preview_free_mode.py`, `app_config.py`, `admin/admin.py`, `templates/admin_dashboard_content.html`, `templates/admin_ads.html` |
| Marketplace payment mode | `marketplace/market.py` |
| Ad checkout, delivery, and tracking | `payments/payments.py`, `ads/delivery.py`, `ads/tracking.py` |
| Find Your Match and Boost Your Profile | `payments/browse_access.py`, `payments/payment_service.py`, `utils/matchmaking_boosts.py`, `matchmaking/matchmake.py` |
| Focused tests | `tests/test_preview_free_checkout.py`, `tests/test_marketplace_pricing_admin.py` |

No database schema or migration was added. Existing payment prices and provider verification were not changed.

## Verification performed

Focused tests were run against isolated SQLite with `.env` loading disabled:

```text
tests/test_preview_free_checkout.py
tests/test_marketplace_pricing_admin.py
tests/test_ad_delivery_e2e.py
tests/test_matchmaking_pricing.py

40 passed, 32 warnings in 49.05s
```

`git diff --check` and Python compilation of the touched Python files also passed. The test warnings were existing dependency and SQLAlchemy deprecation warnings; no test failed in the final focused run. No full suite, live payment, preview browser, or VPS check was performed.

## Before preview review

Set the two environment variables above in the **preview application only**, restart preview, and confirm that the super-admin dashboard displays the toggle. Test free mode by creating an ad and approving it, granting Find Your Match access, activating a boost, and posting to the marketplace. Switch back to paid mode and confirm new attempts reach the existing checkout flows. This implementation has not yet been pushed or deployed.
