import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

import certifi
from django.conf import settings

SANDBOX_URL = "https://api.sandbox.africastalking.com/version1/messaging"
LIVE_URL = "https://api.africastalking.com/version1/messaging"


def normalise_phone(phone: str) -> str:
    """Convert 07XXXXXXXX / 01XXXXXXXX / 2547XXXXXXXX to +254XXXXXXXXX."""
    phone = phone.strip().replace(" ", "")
    if phone.startswith("0"):
        return "+254" + phone[1:]
    if phone.startswith("254"):
        return "+" + phone
    if not phone.startswith("+"):
        return "+254" + phone
    return phone


def _send_sms(message: str, phone: str) -> bool:
    """Send one SMS through Africa's Talking. Returns True when the API accepted it."""
    # Africa's Talking uses the username "sandbox" for its test environment.
    url = SANDBOX_URL if settings.AT_USERNAME == "sandbox" else LIVE_URL

    payload = urllib.parse.urlencode({
        "username": settings.AT_USERNAME,
        "to": phone,
        "message": message,
    }).encode("utf-8")

    req = urllib.request.Request(url, data=payload, method="POST")
    req.add_header("apiKey", settings.AT_API_KEY)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    req.add_header("Accept", "application/json")

    # Verify the server certificate using certifi's CA bundle (works on Windows too).
    ctx = ssl.create_default_context(cafile=certifi.where())

    try:
        with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
            body = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        print(f"[SMS] HTTP {e.code} from Africa's Talking")
        return False

    recipients = body.get("SMSMessageData", {}).get("Recipients", [])
    ok = bool(recipients) and all(r.get("statusCode") in (100, 101, 102) for r in recipients)
    print(f"[SMS] {'sent' if ok else 'not delivered'} (recipients: {len(recipients)})")
    return ok


def send_order_received_sms(order):
    """Send 'Order Received' SMS to the customer and notify the owner."""
    try:
        items = order.items.select_related("service").all()
        service_list = ", ".join(f"{item.service.name} x{item.quantity}" for item in items)

        customer_message = (
            f"Hi {order.customer_name}, your FreshWash order #{order.id} has been received!\n"
            f"Services: {service_list}\n"
            f"We will notify you when it is ready. Thank you!"
        )
        _send_sms(customer_message, normalise_phone(order.phone_number))

        owner_phone = getattr(settings, "OWNER_PHONE", "")
        if owner_phone:
            owner_message = (
                f"New order #{order.id} received!\n"
                f"Customer: {order.customer_name} ({order.phone_number})\n"
                f"Services: {service_list}\n"
                f"Total: KES {order.total_price()}"
            )
            _send_sms(owner_message, normalise_phone(owner_phone))

        return True

    except Exception as e:
        print(f"[SMS ERROR] Could not send order received SMS: {e}")
        return False


def send_order_ready_sms(order):
    """Send 'Order Ready' SMS when staff marks the order ready for pickup."""
    try:
        message = (
            f"Hi {order.customer_name}, your FreshWash order #{order.id} is READY for pickup!\n"
            f"Please collect your laundry at your earliest convenience. Thank you!"
        )
        return _send_sms(message, normalise_phone(order.phone_number))

    except Exception as e:
        print(f"[SMS ERROR] Could not send order ready SMS: {e}")
        return False