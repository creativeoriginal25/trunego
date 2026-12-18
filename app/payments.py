"""Razorpay Test Mode (sandbox) payment integration for TruWork.

When RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are set in .env, orders are created
and verified against Razorpay's REST API in Test Mode. When unset, a clearly
labeled local sandbox mode generates deterministic test orders and still enforces
HMAC-SHA256 signature, order, amount, and currency verification on the backend.
"""
import hashlib
import hmac
import secrets
from typing import Optional

import httpx

from . import config

_LOCAL_TEST_SECRET = "truwork-local-sandbox-secret"


class PaymentError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def is_razorpay_configured() -> bool:
    return bool(config.RAZORPAY_KEY_ID and config.RAZORPAY_KEY_SECRET)


def _signing_secret() -> str:
    return config.RAZORPAY_KEY_SECRET or _LOCAL_TEST_SECRET


def _webhook_secret() -> str:
    return config.RAZORPAY_WEBHOOK_SECRET or config.RAZORPAY_KEY_SECRET or _LOCAL_TEST_SECRET


def create_razorpay_order(amount_paise: int, receipt: str, notes: Optional[dict] = None) -> dict:
    if amount_paise <= 0:
        raise PaymentError(422, "Payment amount must be greater than zero.")
    if is_razorpay_configured():
        try:
            resp = httpx.post(
                "https://api.razorpay.com/v1/orders",
                auth=(config.RAZORPAY_KEY_ID, config.RAZORPAY_KEY_SECRET),
                json={
                    "amount": amount_paise,
                    "currency": "INR",
                    "receipt": receipt[:40],
                    "notes": notes or {},
                },
                timeout=10.0,
            )
        except httpx.HTTPError as e:
            raise PaymentError(502, f"Could not reach Razorpay sandbox: {e}") from e
        if resp.status_code >= 400:
            raise PaymentError(502, f"Razorpay order creation failed ({resp.status_code}).")
        data = resp.json()
        return {
            "order_id": data["id"],
            "amount_paise": int(data["amount"]),
            "currency": data.get("currency", "INR"),
            "key_id": config.RAZORPAY_KEY_ID,
            "mode": "razorpay_test",
        }

    # Local sandbox mode (no live Razorpay keys required for offline/demo)
    return {
        "order_id": f"order_sandbox_{secrets.token_hex(8)}",
        "amount_paise": amount_paise,
        "currency": "INR",
        "key_id": None,
        "mode": "local_sandbox",
    }


def sign_payload(order_id: str, payment_id: str) -> str:
    msg = f"{order_id}|{payment_id}".encode()
    return hmac.new(_signing_secret().encode(), msg, hashlib.sha256).hexdigest()


def verify_checkout_signature(order_id: str, payment_id: str, signature: str) -> bool:
    if not order_id or not payment_id or not signature:
        return False
    expected = sign_payload(order_id, payment_id)
    return hmac.compare_digest(expected, signature)


def verify_payment_with_razorpay(payment_id: str, expected_order_id: str, expected_amount_paise: int) -> None:
    """When Razorpay Test Mode keys are set, fetch payment from Razorpay to verify order, amount, currency & status."""
    if not is_razorpay_configured():
        return
    try:
        resp = httpx.get(
            f"https://api.razorpay.com/v1/payments/{payment_id}",
            auth=(config.RAZORPAY_KEY_ID, config.RAZORPAY_KEY_SECRET),
            timeout=10.0,
        )
    except httpx.HTTPError as e:
        raise PaymentError(502, f"Could not verify payment with Razorpay: {e}") from e
    if resp.status_code >= 400:
        raise PaymentError(400, "Payment record not found in Razorpay.")
    p = resp.json()
    if p.get("order_id") != expected_order_id:
        raise PaymentError(400, "Payment order ID mismatch.")
    if int(p.get("amount", 0)) != expected_amount_paise:
        raise PaymentError(400, "Payment amount mismatch.")
    if p.get("currency") != "INR":
        raise PaymentError(400, "Payment currency must be INR.")
    if p.get("status") != "captured":
        raise PaymentError(400, f"Payment is not captured (status: {p.get('status')}).")


def verify_webhook_signature(raw_body: bytes, signature: Optional[str]) -> bool:
    if not signature:
        return False
    expected = hmac.new(_webhook_secret().encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
