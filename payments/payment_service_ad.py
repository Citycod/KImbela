# payment_service_ad.py
import json
from flask import url_for
from extensions import db
from models import PaymentTransaction, AdCampaign, User
import time
from datetime import datetime, timedelta
import logging
from decimal import Decimal, InvalidOperation
from time_utils import utcnow
from ads.delivery import configured_views_per_usd

logger = logging.getLogger(__name__)


class AdCampaignPaymentService:
    def __init__(self):
        # Lazy import to avoid circular imports
        from .payment_service import BasePaymentService

        self.base = BasePaymentService()

        # ✅ FIX: Access Flutterwave credentials through the base service
        self.FLW_SECRET_KEY = self.base.flutterwave_secret_key
        self.flutterwave_base_url = self.base.flutterwave_base_url

    def _http_request(self, method, url, **kwargs):
        """Delegate HTTP requests to base service"""
        return self.base._http_request(method, url, **kwargs)

    def _send_email(self, subject, recipient, html_body):
        """Delegate email sending to base service"""
        return self.base._send_email(subject, recipient, html_body)

    def create_ad_campaign_payment(self, user, campaign, currency="USD", gateway="flutterwave"):
        """Create a Flutterwave checkout for an ad campaign."""
        try:
            if gateway != "flutterwave":
                return {"success": False, "error": "Unsupported ad payment gateway"}
            currency = self.base.normalize_currency(currency)
            print(f"🟡 [AD PAYMENT] Starting payment for campaign: {campaign.id}, Gateway: {gateway}")
            
            # Generate unique transaction reference
            tx_ref = f"KIMBELA_AD_{campaign.id}_{int(time.time())}"

            # Auto-convert to NGN for Flutterwave checkout
            checkout_currency = currency
            checkout_amount = float(campaign.budget)

#            if gateway == "paystack" and checkout_currency == "USD":
#                checkout_currency = "NGN"
#                rate = float(self.base.get_ngn_rate())
#                checkout_amount = round(checkout_amount * rate, 2)
#                print(f"🟡 [AD PAYMENT] Converted USD {campaign.budget} to NGN {checkout_amount} at rate {rate}")
            if gateway == "flutterwave" and checkout_currency == "USD":
                # Convert USD to NGN for Flutterwave — all payments in Naira
                checkout_currency = "NGN"
                rate = float(self.base.get_ngn_rate())
                checkout_amount = round(checkout_amount * rate, 2)
                print(f"🟡 [AD PAYMENT] Converted USD {campaign.budget} to NGN {checkout_amount} at rate {rate}")

            # if gateway == "paystack":
            #     payment_data = {
            #         "email": user.email,
            #         "amount": int(checkout_amount * 100),  # Paystack uses kobo
            #         "currency": checkout_currency,
            #         "reference": tx_ref,
            #         "callback_url": url_for("payments.payment_callback", _external=True),
            #         "metadata": {
            #             "user_id": user.id,
            #             "campaign_id": campaign.id,
            #             "transaction_type": "ad_campaign",
            #         }
            #     }
            #     
            #     headers = {
            #         "Authorization": f"Bearer {self.base.paystack_secret_key}",
            #         "Content-Type": "application/json",
            #     }
            #
            #     print(f"🟡 [AD PAYMENT] Sending request to Paystack...")
            #     
            #     response = self._http_request(
            #         "POST",
            #         f"{self.base.paystack_base_url}/transaction/initialize",
            #         headers=headers,
            #         json=payment_data,
            #         timeout=30,
            #     )
            #
            #     if response.status_code == 200:
            #         result = response.json()
            #         if result.get("status") is True:
            #             payment_url = result["data"]["authorization_url"]
            #             
            #             payment = PaymentTransaction(
            #                 user_id=user.id,
            #                 campaign_id=campaign.id,
            #                 amount=checkout_amount,
            #                 currency=checkout_currency,
            #                 gateway_reference=tx_ref,
            #                 gateway="paystack",
            #                 status="pending",
            #                 transaction_type="ad_campaign",
            #             )
            #             db.session.add(payment)
            #             db.session.commit()
            #
            #             return {
            #                 "success": True,
            #                 "payment_url": payment_url,
            #                 "gateway_payment_id": tx_ref,
            #                 "message": "Ad campaign payment initiated successfully via Paystack",
            #             }
            #         else:
            #             return {"success": False, "error": f"Paystack error: {result.get('message')}"}
            #     else:
            #         return {"success": False, "error": f"Paystack returned error: {response.status_code}"}

#            if gateway == "monnify":
#                token = self.base.get_monnify_token()
#                if not token:
#                    return {"success": False, "error": "Monnify authentication failed"}

#                payment_data = {
#                    "amount": checkout_amount,
#                    "customerName": user.first_name or user.email.split("@")[0],
#                    "customerEmail": user.email,
#                    "paymentReference": tx_ref,
#                    "paymentDescription": f"Ad Campaign: {campaign.title}",
#                    "currencyCode": checkout_currency,
#                    "contractCode": self.base.monnify_contract_code,
#                    "redirectUrl": url_for("payments.payment_callback", _external=True),
#                    "paymentMethods": ["CARD", "ACCOUNT_TRANSFER"]
#                }
                
#                headers = {
#                    "Authorization": f"Bearer {token}",
#                    "Content-Type": "application/json",
#                }

#                response = self._http_request(
#                    "POST",
#                    f"{self.base.monnify_base_url}/merchant/transactions/init-transaction",
#                    headers=headers,
#                    json=payment_data,
#                    timeout=30,
#                )

#                if response.status_code == 200:
#                    result = response.json()
#                    if result.get("requestSuccessful"):
#                        payment_url = result["responseBody"]["checkoutUrl"]
                        
#                        payment = PaymentTransaction(
#                            user_id=user.id,
#                            campaign_id=campaign.id,
#                            amount=checkout_amount,
#                            currency=checkout_currency,
#                            gateway_reference=tx_ref,
#                            gateway="monnify",
#                            status="pending",
#                            transaction_type="ad_campaign",
#                        )
#                        db.session.add(payment)
#                        db.session.commit()

#                        return {
#                            "success": True,
#                            "payment_url": payment_url,
#                            "gateway_payment_id": tx_ref,
#                            "message": "Ad campaign payment initiated successfully via Monnify",
#                        }
#                    else:
#                        return {"success": False, "error": f"Monnify error: {result.get('responseMessage')}"}
#                else:
#                    return {"success": False, "error": f"Monnify returned error: {response.status_code}"}

#            elif gateway == "stripe":
#                try:
#                    import stripe
#                    stripe.api_key = self.base.stripe_secret_key
                    
#                    callback_url = url_for("payments.payment_callback", _external=True)
                    
#                    session = stripe.checkout.Session.create(
#                        payment_method_types=['card'],
#                        line_items=[{
#                            'price_data': {
#                                'currency': checkout_currency.lower(),
#                                'product_data': {
#                                    'name': f"Kimbela Ad Campaign: {campaign.title}",
#                                },
#                                'unit_amount': int(checkout_amount * 100),
#                            },
#                            'quantity': 1,
#                        }],
#                        mode='payment',
#                        success_url=callback_url + f"?tx_ref={tx_ref}&status=successful",
#                        cancel_url=callback_url + f"?tx_ref={tx_ref}&status=cancelled",
#                        client_reference_id=tx_ref,
#                        metadata={
#                            "user_id": user.id,
#                            "campaign_id": campaign.id,
#                            "transaction_type": "ad_campaign",
#                        }
#                    )
                    
#                    payment = PaymentTransaction(
#                        user_id=user.id,
#                        campaign_id=campaign.id,
#                        amount=checkout_amount,
#                        currency=checkout_currency,
#                        gateway_reference=tx_ref,
#                        gateway="stripe",
#                        status="pending",
#                        transaction_type="ad_campaign",
#                    )
#                    db.session.add(payment)
#                    db.session.commit()

#                    return {
#                        "success": True,
#                        "payment_url": session.url,
#                        "gateway_payment_id": tx_ref,
#                        "message": "Ad campaign payment initiated successfully via Stripe",
#                    }
#                except Exception as e:
#                    return {"success": False, "error": f"Stripe error: {str(e)}"}
            
            # Prepare payment data for Flutterwave
            payment_data = {
                "tx_ref": tx_ref,
                "amount": str(checkout_amount),
                "currency": checkout_currency,
                "redirect_url": url_for("payments.payment_callback", _external=True),
                "customer": {
                    "email": user.email,
                    "name": user.first_name or user.email.split("@")[0],
                },
                "meta": {
                    "user_id": user.id,
                    "campaign_id": campaign.id,
                    "transaction_type": "ad_campaign",
                },
                "customizations": {
                    "title": "Kimbela Ads",
                    "description": f"Ad Campaign: {campaign.title}",
                    "logo": url_for(
                        "static", filename="images/logo.png", _external=True
                    ),
                },
            }

            headers = {
                "Authorization": f"Bearer {self.FLW_SECRET_KEY}",
                "Content-Type": "application/json",
            }

            print(f"🟡 [AD PAYMENT] Sending request to Flutterwave...")

            response = self._http_request(
                "POST",
                f"{self.flutterwave_base_url}/payments",
                headers=headers,
                json=payment_data,
                timeout=30,
            )

            print(f"🟡 [AD PAYMENT] Response status: {response.status_code}")

            if response.status_code == 200:
                result = response.json()
                print(
                    f"🟡 [AD PAYMENT] Flutterwave response: {json.dumps(result, indent=2)}"
                )

                if result.get("status") == "success":
                    payment_url = result["data"]["link"]
                    print(f"✅ [AD PAYMENT] Payment URL generated: {payment_url}")

                    # Create payment record
                    payment = PaymentTransaction(
                        user_id=user.id,
                        campaign_id=campaign.id,
                        amount=checkout_amount,
                        currency=checkout_currency,
                        gateway_reference=tx_ref,
                        gateway_payment_id=str(result["data"].get("id") or ""),
                        gateway="flutterwave",
                        status="pending",
                        transaction_type="ad_campaign",
                    )
                    db.session.add(payment)
                    db.session.commit()

                    return {
                        "success": True,
                        "payment_url": payment_url,
                        "gateway_payment_id": tx_ref,
                        "message": "Ad campaign payment initiated successfully",
                    }
                else:
                    error_msg = result.get("message", "Unknown Flutterwave error")
                    print(f"🔴 [AD PAYMENT] Flutterwave error: {error_msg}")
                    return {
                        "success": False,
                        "error": f"Payment gateway error: {error_msg}",
                    }
            else:
                error_text = response.text
                print(
                    f"🔴 [AD PAYMENT] HTTP error {response.status_code}: {error_text}"
                )
                return {
                    "success": False,
                    "error": f"Payment gateway returned error: {response.status_code}",
                }

        except Exception as e:
            print(f"🔴 [AD PAYMENT] Exception: {str(e)}")
            import traceback

            print(f"🔴 [AD PAYMENT] Traceback: {traceback.format_exc()}")
            return {"success": False, "error": "Payment processing error"}

    def handle_ad_payment_success(self, transaction_id, verification_data=None):
        """Activate an ad only after independently verifying its exact payment."""
        try:
            transaction = PaymentTransaction.query.filter_by(id=transaction_id).populate_existing().with_for_update().first()
            if not transaction or transaction.transaction_type != "ad_campaign" or transaction.gateway != "flutterwave":
                return False
            campaign = AdCampaign.query.filter_by(
                id=transaction.campaign_id, user_id=transaction.user_id
            ).populate_existing().with_for_update().first()
            if campaign is None or not transaction.gateway_reference:
                return False
            if transaction.status == "completed":
                return True

            # Never trust the redirect query or webhook body as proof of payment.
            provider_id = (verification_data or {}).get("id") if isinstance(verification_data, dict) else None
            verification = self.base.resolve_flutterwave_verification(
                tx_ref=transaction.gateway_reference, transaction_id=provider_id
            )
            if not verification.get("success"):
                return False
            payment_data = verification.get("data") or {}
            try:
                expected = Decimal(str(transaction.amount)).quantize(Decimal("0.01"))
                actual = Decimal(str(payment_data.get("amount"))).quantize(Decimal("0.01"))
            except (InvalidOperation, TypeError, ValueError):
                return False
            gateway_id = payment_data.get("id")
            if (
                str(payment_data.get("status") or "").lower() not in {"successful", "completed"}
                or payment_data.get("tx_ref") != transaction.gateway_reference
                or payment_data.get("currency") != transaction.currency
                or not expected.is_finite() or not actual.is_finite() or expected <= 0
                or actual != expected or not gateway_id
                or PaymentTransaction.query.filter(
                    PaymentTransaction.gateway_payment_id == str(gateway_id),
                    PaymentTransaction.id != transaction.id,
                ).first() is not None
            ):
                return False

            transaction.status = "completed"
            transaction.gateway_status = payment_data["status"]
            transaction.gateway_payment_id = str(gateway_id)
            try:
                metadata = json.loads(transaction.gateway_metadata or "{}")
                if not isinstance(metadata, dict):
                    metadata = {}
            except (TypeError, ValueError):
                metadata = {}
            metadata["verification"] = payment_data
            transaction.updated_at = utcnow()
            if campaign.payment_status == "paid":
                metadata["refund_due"] = True
                transaction.gateway_metadata = json.dumps(metadata)
                db.session.commit()
                return True

            transaction.gateway_metadata = json.dumps(metadata)
            campaign.payment_status = "paid"
            campaign.status = "in_review"
            campaign.payment_gateway = "flutterwave"
            campaign.payment_id = transaction.gateway_payment_id
            now = utcnow()
            campaign.paid_at = now
            campaign.start_date = None
            campaign.end_date = None
            views_per_usd = configured_views_per_usd()
            campaign.impressions_purchased = (
                int(Decimal(str(campaign.budget)) * views_per_usd)
                if views_per_usd is not None
                else None
            )
            campaign.updated_at = now
            db.session.commit()
            self.send_ad_payment_success_email(
                transaction.user_id, campaign, transaction
            )
            return True
        except Exception:
            db.session.rollback()
            logger.exception("Ad payment activation failed for transaction %s", transaction_id)
            return False

    def handle_ad_payment_failure(self, transaction_id, payment_data=None):
        """Handle failed ad campaign payment"""
        try:
            transaction = PaymentTransaction.query.filter_by(id=transaction_id).populate_existing().with_for_update().first()
            if not transaction:
                return False
            campaign = AdCampaign.query.get(transaction.campaign_id)
            if transaction.status == "completed" or (campaign and campaign.payment_status == "paid"):
                return True

            gateway_status = (
                payment_data.get("status", "failed") if payment_data else "failed"
            )
            if self.base.is_success_status(gateway_status) or self.base.is_pending_status(
                gateway_status
            ):
                transaction.gateway_status = gateway_status
                transaction.gateway_metadata = (
                    json.dumps(payment_data)
                    if payment_data
                    else transaction.gateway_metadata
                )
                transaction.updated_at = utcnow()
                db.session.commit()
                return True

            # Update transaction status
            transaction.status = "failed"
            transaction.gateway_status = gateway_status
            transaction.gateway_metadata = (
                json.dumps(payment_data)
                if payment_data
                else transaction.gateway_metadata
            )
            transaction.updated_at = utcnow()

            if campaign:
                campaign.payment_status = "failed"
                campaign.status = "pending"
                campaign.updated_at = utcnow()
                self.send_ad_payment_failed_email(
                    transaction.user_id, campaign, transaction
                )

            db.session.commit()
            return True

        except Exception as e:
            db.session.rollback()
            return False

    def send_ad_payment_success_email(self, user_id, campaign, transaction):
        """Send payment success email for ad campaigns"""
        try:
            user = User.query.get(user_id)
            if not user:
                return False

            duration_days = getattr(campaign, "duration_days", 30)

            subject = "Your Kimbela Ad Campaign Is Under Review"

            html_body = f"""
            <!DOCTYPE html>
            <html>
            <head>
                <style>
                    body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
                    .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
                    .header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; padding: 20px; text-align: center; border-radius: 10px 10px 0 0; }}
                    .content {{ background: #f9f9f9; padding: 20px; border-radius: 0 0 10px 10px; }}
                    .details {{ background: white; padding: 15px; border-radius: 5px; margin: 10px 0; }}
                    .footer {{ text-align: center; margin-top: 20px; color: #666; font-size: 12px; }}
                </style>
            </head>
            <body>
                <div class="container">
                    <div class="header">
                        <h1>Ad Campaign Under Review</h1>
                        <p>Your payment has been received</p>
                    </div>
                    <div class="content">
                        <p>Hello {user.full_name},</p>
                        <p>Your ad campaign payment was received. Our team will review the campaign before it appears on Kimbela.</p>
                        
                        <div class="details">
                            <h3>📊 Campaign Details</h3>
                            <p><strong>Campaign Title:</strong> {campaign.title}</p>
                            <p><strong>Description:</strong> {campaign.description or 'N/A'}</p>
                            <p><strong>Total Amount:</strong> {transaction.amount:.2f} {transaction.currency}</p>
                            <p><strong>Duration:</strong> {duration_days} days</p>
                            <p><strong>Status:</strong> Under review</p>
                        </div>
                        
                        <div class="details">
                            <h3>📈 What's Next?</h3>
                            <p>• We will notify you after the review.</p>
                            <p>• Your {duration_days}-day campaign begins when approved.</p>
                        </div>
                        
                        <p>Need help? Contact our support team anytime.</p>
                        
                        <p>Best regards,<br>The Kimbela Team</p>
                    </div>
                    <div class="footer">
                        <p>© 2024 Kimbela. All rights reserved.</p>
                    </div>
                </div>
            </body>
            </html>
            """

            return self._send_email(subject, user.email, html_body)

        except Exception as e:
            print(f"❌ Failed to send ad success email: {str(e)}")
            return False

    def send_ad_payment_failed_email(self, user_id, campaign, transaction):
        """Send payment failure email for ad campaigns"""
        try:
            user = User.query.get(user_id)
            if not user:
                return False

            subject = "❌ Payment Failed - Kimbela Ad Campaign"

            html_body = f"""
            <!DOCTYPE html>
            <html>
            <head>
                <style>
                    body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
                    .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
                    .header {{ background: #dc3545; color: white; padding: 20px; text-align: center; border-radius: 10px 10px 0 0; }}
                    .content {{ background: #f9f9f9; padding: 20px; border-radius: 0 0 10px 10px; }}
                    .footer {{ text-align: center; margin-top: 20px; color: #666; font-size: 12px; }}
                </style>
            </head>
            <body>
                <div class="container">
                    <div class="header">
                        <h1>❌ Payment Failed</h1>
                        <p>Your Kimbela ad campaign payment was not successful</p>
                    </div>
                    <div class="content">
                        <p>Hello {user.full_name},</p>
                        <p>We were unable to process the payment for your ad campaign. Your campaign has been saved as a draft and will not be activated until payment is completed.</p>
                        
                        <p><strong>Campaign:</strong> {campaign.title}</p>
                        <p><strong>Amount:</strong> {transaction.amount:.2f} {transaction.currency}</p>
                        
                        <p>You can retry the payment from your dashboard or try a different payment method.</p>
                        
                        <p>If you believe this is an error, please contact our support team for assistance.</p>
                        
                        <p>Best regards,<br>The Kimbela Team</p>
                    </div>
                    <div class="footer">
                        <p>© 2024 Kimbela. All rights reserved.</p>
                    </div>
                </div>
            </body>
            </html>
            """

            return self._send_email(subject, user.email, html_body)

        except Exception as e:
            print(f"❌ Failed to send ad failure email: {str(e)}")
            return False
