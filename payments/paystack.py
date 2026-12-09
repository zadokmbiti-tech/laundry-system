"""Thin wrapper around the Paystack REST API (hosted/redirect checkout)."""
import hashlib
import hmac
from decimal import Decimal

import requests
from django.conf import settings

PAYSTACK_BASE_URL = "https://api.paystack.co"
REQUEST_TIMEOUT = 20  # seconds


class PaystackError(Exception):
    """Raised when Paystack rejects a request or cannot be reached."""


def _headers():
    secret = getattr(settings, "PAYSTACK_SECRET_KEY", "")
    if not secret:
        raise PaystackError("Paystack is not configured (PAYSTACK_SECRET_KEY is missing).")
    return {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }


def to_subunit(amount):
    """Paystack wants the amount in the smallest currency unit (KES 100.00 -> 10000)."""
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1")))


def initialize_transaction(email, amount, reference, callback_url, metadata=None):
    """Create a Paystack checkout session. Returns the 'data' dict
    (authorization_url, access_code, reference)."""
    payload = {
        "email": email,
        "amount": str(to_subunit(amount)),
        "currency": getattr(settings, "PAYSTACK_CURRENCY", "KES"),
        "reference": reference,
        "callback_url": callback_url,
        "metadata": metadata or {},
    }
    try:
        r = requests.post(
            f"{PAYSTACK_BASE_URL}/transaction/initialize",
            json=payload,
            headers=_headers(),
            timeout=REQUEST_TIMEOUT,
        )
        body = r.json()
    except (requests.RequestException, ValueError) as e:
        raise PaystackError(f"Could not reach Paystack: {e}")

    if not r.ok or not body.get("status"):
        raise PaystackError(body.get("message") or "Paystack could not start the payment.")
    return body["data"]


def verify_transaction(reference):
    """Ask Paystack for the real status of a transaction. Returns the 'data' dict."""
    try:
        r = requests.get(
            f"{PAYSTACK_BASE_URL}/transaction/verify/{reference}",
            headers=_headers(),
            timeout=REQUEST_TIMEOUT,
        )
        body = r.json()
    except (requests.RequestException, ValueError) as e:
        raise PaystackError(f"Could not reach Paystack: {e}")

    if not r.ok or not body.get("status"):
        raise PaystackError(body.get("message") or "Could not verify the payment.")
    return body["data"]


def signature_is_valid(raw_body, signature):
    """Check the X-Paystack-Signature header: HMAC-SHA512 of the raw body, keyed with the secret key."""
    secret = getattr(settings, "PAYSTACK_SECRET_KEY", "")
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature)
