import hmac
import re
import traceback

from django.conf import settings
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from orders.models import Order, OrderItem
from orders.sms import send_order_ready_sms, send_order_received_sms
from services.models import Service

SERVICES_PER_PAGE = 5
MAX_QUANTITY = 100
PHONE_RE = re.compile(r"^(?:\+?254|0)[17]\d{8}$")

STATUS_MAP = {
    "1": "received",
    "2": "washing",
    "3": "drying",
    "4": "ready",
    "5": "delivered",
}


# ── Helpers ───────────────────────────────────────────────────────────────────

def get_services_page(page):
    services = list(Service.objects.all())
    start = (page - 1) * SERVICES_PER_PAGE
    end = start + SERVICES_PER_PAGE
    return services[start:end], end < len(services)


def _service_list(page, header, final_if_no_more=False):
    page_services, has_more = get_services_page(page)
    if not page_services:
        return "END No services available."
    verb = "CON" if (has_more or not final_if_no_more) else "END"
    response = f"{verb} {header}\n"
    for i, s in enumerate(page_services, start=1):
        response += f"{i}. {s.name} KSh{s.price}\n"
    if has_more:
        response += f"{SERVICES_PER_PAGE + 1}. More..."
    return response.rstrip("\n")


def _get_order(raw_id):
    """Return the Order for a user-typed id, or None if it is not a valid id."""
    if not raw_id.isdigit():
        return None
    return Order.objects.filter(id=int(raw_id)).first()


def _digits_tail(phone):
    """Last 9 digits of a phone number, so 0712..., 254712... and +254712... all match."""
    return re.sub(r"\D", "", phone)[-9:]


def _staff_pin_ok(pin):
    configured = getattr(settings, "USSD_STAFF_PIN", "")
    return bool(configured) and hmac.compare_digest(pin, configured)


def _create_order(name, phone, choice, page_offset, quantity_raw):
    name = name.strip()
    phone = phone.strip()
    if not name or len(name) > 100:
        return "END Invalid name. Please try again."
    if not PHONE_RE.match(phone.replace(" ", "")):
        return "END Invalid phone number. Use 07XXXXXXXX."
    if not choice.isdigit() or not quantity_raw.isdigit():
        return "END Invalid selection. Please try again."

    quantity = int(quantity_raw)
    if not 1 <= quantity <= MAX_QUANTITY:
        return f"END Quantity must be between 1 and {MAX_QUANTITY}."

    service_index = int(choice) - 1 + page_offset
    services = list(Service.objects.all())
    if not 0 <= service_index < len(services):
        return "END Invalid service selection."
    service = services[service_index]

    order = Order.objects.create(customer_name=name, phone_number=phone, status="received")
    OrderItem.objects.create(order=order, service=service, quantity=quantity, price=service.price)
    send_order_received_sms(order)

    return (
        "END Order placed!\n"
        f"Order ID: #{order.id}\n"
        f"Service: {service.name}\n"
        f"Qty: {quantity}\n"
        f"Total: KSh {service.price * quantity}\n"
        "Thank you for choosing FreshWash!"
    )


# ── Customer menu ─────────────────────────────────────────────────────────────

def _place_order(parts):
    n = len(parts)
    if n == 2:
        return "CON Enter your Full Name:"
    if n == 3:
        return "CON Enter your Phone Number\n(e.g. 0712345678):"
    if n == 4:
        return _service_list(1, "Select a Service:")
    more = str(SERVICES_PER_PAGE + 1)
    if n == 5:
        if parts[4] == more:
            return _service_list(2, "Select a Service (2):")
        return "CON Enter Quantity\n(number of items):"
    if n == 6:
        if parts[4] == more:
            return "CON Enter Quantity\n(number of items):"
        return _create_order(parts[2], parts[3], parts[4], 0, parts[5])
    if n == 7 and parts[4] == more:
        return _create_order(parts[2], parts[3], parts[5], SERVICES_PER_PAGE, parts[6])
    return "END Invalid selection. Please try again."


def _check_status(parts, caller):
    if len(parts) == 2:
        return "CON Enter your Order ID:"
    if len(parts) != 3:
        return "END Invalid selection. Please try again."
    order = _get_order(parts[2])
    # Only the number that placed the order may see it.
    if not order or _digits_tail(order.phone_number) != _digits_tail(caller):
        return f"END Order #{parts[2]} not found."
    first_item = order.items.select_related("service").first()
    service_name = first_item.service.name if first_item else "N/A"
    return (
        f"END Order #{order.id}\n"
        f"Name: {order.customer_name}\n"
        f"Service: {service_name}\n"
        f"Status: {order.status.upper()}\n"
        f"Total: KSh {order.total_price()}"
    )


def _make_payment(parts):
    if len(parts) == 2:
        return "CON Enter your Order ID to pay:"
    if len(parts) != 3:
        return "END Invalid selection. Please try again."
    order = _get_order(parts[2])
    if not order:
        return f"END Order #{parts[2]} not found."

    from payments.models import MpesaPayment, Payment
    from payments.mpesa import stk_push

    total = order.total_price()
    phone = order.phone_number.strip().replace("+", "").replace(" ", "")
    if phone.startswith("0"):
        phone = "254" + phone[1:]

    try:
        result = stk_push(phone, total, order.id)
    except Exception:
        traceback.print_exc()
        return "END Payment could not be started. Please try again later."

    if result.get("ResponseCode") != "0":
        error = result.get("errorMessage") or result.get("ResponseDescription", "Failed")
        return f"END Payment failed: {error}"

    MpesaPayment.objects.create(
        order_id=order.id,
        checkout_request_id=result["CheckoutRequestID"],
        merchant_request_id=result["MerchantRequestID"],
        amount=total,
        phone_number=phone,
        status="pending",
    )
    # Same record the web checkout creates, so the staff dashboard shows this payment
    # and the M-Pesa callback can mark it paid.
    Payment.objects.create(
        order=order,
        payment_method="MPESA",
        phone_number=phone,
        checkout_request_id=result["CheckoutRequestID"],
        status="pending",
    )
    return (
        "END Payment request sent!\n"
        f"Order #{order.id} - KSh {total}\n"
        "Check your phone for M-Pesa prompt.\n"
        "Thank you for using FreshWash!"
    )


def _customer_menu(parts, caller):
    if len(parts) == 1:
        return (
            "CON Customer Menu\n"
            "1. Place a New Order\n"
            "2. Check Order Status\n"
            "3. Make a Payment\n"
            "4. View Services & Prices"
        )
    choice = parts[1]
    if choice == "1":
        return _place_order(parts)
    if choice == "2":
        return _check_status(parts, caller)
    if choice == "3":
        return _make_payment(parts)
    if choice == "4" and len(parts) == 2:
        return _service_list(1, "Services & Prices:", final_if_no_more=True)
    return "END Invalid selection. Please try again."


# ── Staff menu ────────────────────────────────────────────────────────────────

def _staff_menu(parts):
    if not getattr(settings, "USSD_STAFF_PIN", ""):
        return "END Staff menu is not available."
    if len(parts) == 1:
        return "CON Staff Menu\nEnter your PIN:"

    # The PIN is re-checked on EVERY step, not only the first one.
    if not _staff_pin_ok(parts[1]):
        return "END Invalid PIN. Access denied."
    if len(parts) == 2:
        return (
            "CON Staff Dashboard\n"
            "1. View Today's Orders\n"
            "2. Update Order Status\n"
            "3. View Today's Revenue"
        )

    action = parts[2]
    today = timezone.now().date()

    if action == "1" and len(parts) == 3:
        orders = Order.objects.filter(created_at__date=today).order_by("-id")[:5]
        if not orders:
            return "END No orders today yet."
        response = "END Today's Orders:\n"
        for o in orders:
            response += f"#{o.id} {o.customer_name} - {o.status.upper()}\n"
        return response.rstrip("\n")

    if action == "2":
        if len(parts) == 3:
            return "CON Enter Order ID to update:"
        order = _get_order(parts[3])
        if not order:
            return f"END Order #{parts[3]} not found."
        if len(parts) == 4:
            return (
                f"CON Order #{order.id} - {order.customer_name}\n"
                f"Current: {order.status.upper()}\n"
                "Update to:\n"
                "1. Received\n2. Washing\n3. Drying\n4. Ready\n5. Delivered"
            )
        if len(parts) == 5:
            new_status = STATUS_MAP.get(parts[4])
            if not new_status:
                return "END Invalid status selection."
            old_status = order.status
            order.status = new_status
            order.save()
            if new_status == "ready" and old_status != "ready":
                send_order_ready_sms(order)
            return (
                f"END Order #{order.id} updated!\n"
                f"Status: {new_status.upper()}\n"
                f"Customer: {order.customer_name}"
            )

    if action == "3" and len(parts) == 3:
        orders = Order.objects.filter(created_at__date=today)
        total_revenue = sum(o.total_price() for o in orders)
        return (
            "END Today's Summary:\n"
            f"Orders: {orders.count()}\n"
            f"Revenue: KSh {total_revenue}\n"
            f"Date: {today.strftime('%d %b %Y')}"
        )

    return "END Invalid selection. Please try again."


# ── Entry point ───────────────────────────────────────────────────────────────

@csrf_exempt
def ussd_callback(request):
    if request.method != "POST":
        return HttpResponse("Method not allowed", status=405)

    # Optional shared secret: set the callback URL in Africa's Talking to
    # https://YOUR-DOMAIN/ussd/?key=<USSD_SECRET>. If USSD_SECRET is empty this check is skipped.
    secret = getattr(settings, "USSD_SECRET", "")
    if secret and not hmac.compare_digest(request.GET.get("key", ""), secret):
        return HttpResponse("Forbidden", status=403)

    caller = request.POST.get("phoneNumber", "")
    text = request.POST.get("text", "")
    parts = text.split("*") if text else []

    try:
        if not parts:
            response = (
                "CON Welcome to FreshWash\n"
                "1. Customer Menu\n"
                "2. Staff Menu"
            )
        elif parts[0] == "1":
            response = _customer_menu(parts, caller)
        elif parts[0] == "2":
            response = _staff_menu(parts)
        else:
            response = "END Invalid selection. Please try again."
    except Exception:
        traceback.print_exc()  # full details go to the server log only
        response = "END Something went wrong. Please try again."

    return HttpResponse(response, content_type="text/plain")