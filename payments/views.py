import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages

from .models import Payment, MpesaPayment
from orders.models import Order
from .mpesa import stk_push
from . import paystack

# An STK prompt stays active on the customer's phone for roughly a minute.
# While a recent request is still pending we must not send another one,
# otherwise the customer could be charged twice.
STK_PENDING_WINDOW = timedelta(seconds=90)


def _order_is_paid(order):
    """True if the order already has a successful M-Pesa payment or a paid Payment (cash or M-Pesa)."""
    return (
        MpesaPayment.objects.filter(order_id=order.id, status="success").exists()
        or Payment.objects.filter(order=order, status="paid").exists()
    )


def _has_active_stk_request(order):
    """True if an M-Pesa request for this order is still pending and was sent recently."""
    cutoff = timezone.now() - STK_PENDING_WINDOW
    return MpesaPayment.objects.filter(
        order_id=order.id, status="pending", created_at__gte=cutoff
    ).exists()


@login_required(login_url='staff_login')
@require_POST
def update_payment_status(request, payment_id):
    payment = get_object_or_404(Payment, id=payment_id)
    new_status = request.POST.get('status')
    if new_status in ['paid', 'pending', 'failed']:
        payment.status = new_status
        payment.save()
        messages.success(request, f'Payment #{payment.id} status updated to {new_status}.')
    return redirect('staff_dashboard')


@csrf_exempt
def mpesa_callback(request):
    if request.method != "POST":
        return JsonResponse({"error": "Invalid request"}, status=400)

    try:
        data = json.loads(request.body)
        callback = data["Body"]["stkCallback"]
        result_code = callback["ResultCode"]
        result_desc = callback.get("ResultDesc", "")
        checkout_id = callback["CheckoutRequestID"]

        mpesa_payment = MpesaPayment.objects.filter(checkout_request_id=checkout_id).first()
        if mpesa_payment:
            if result_code == 0:
                items = callback["CallbackMetadata"]["Item"]
                meta = {item["Name"]: item.get("Value") for item in items}
                mpesa_payment.status = "success"
                mpesa_payment.mpesa_receipt_number = meta.get("MpesaReceiptNumber", "")
            else:
                mpesa_payment.status = "failed" if result_code != 1032 else "cancelled"
            mpesa_payment.result_desc = result_desc
            mpesa_payment.save()

        payment = Payment.objects.filter(checkout_request_id=checkout_id).first()
        if payment:
            payment.status = "paid" if result_code == 0 else "failed"
            payment.save()

    except Exception as e:
        print("MPESA CALLBACK ERROR:", e)

    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


def payment_page(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    return render(request, "payments/payment_page.html", {
        "order": order,
        "customer_name": order.customer_name,
        "phone": order.phone_number,
    })


def process_payment(request, order_id):
    order = get_object_or_404(Order, id=order_id)

    if request.method == "POST":
        method = request.POST.get("method")

        # Guard 1: already paid (e.g. the customer paid after the waiting page timed out)
        if _order_is_paid(order):
            messages.info(request, "This order has already been paid.")
            return redirect('payments:receipt', order_id=order.id)

        # Guard 2: an M-Pesa prompt is still active on the customer's phone
        if _has_active_stk_request(order):
            return redirect('payments:mpesa_waiting', order_id=order.id)

        if method == "CASH":
            Payment.objects.create(
                order=order,
                payment_method="CASH",
                phone_number=order.phone_number,
                status="paid",
            )
            return redirect('payments:receipt', order_id=order.id)

        elif method == "MPESA":
            phone = order.phone_number.replace('+', '').replace(' ', '')
            amount = order.total_price()

            print(f"[MPESA] Initiating STK Push → phone={phone}, amount={amount}")

            try:
                result = stk_push(phone, amount, order.id)
            except Exception as e:
                print(f"[MPESA ERROR] {str(e)}")
                messages.error(request, f"M-Pesa error: {str(e)}")
                return redirect('payments:payment_page', order_id=order.id)

            print(f"[MPESA] STK Response: {result}")

            if result.get("ResponseCode") == "0":
                MpesaPayment.objects.create(
                    order_id=order.id,
                    checkout_request_id=result["CheckoutRequestID"],
                    merchant_request_id=result["MerchantRequestID"],
                    amount=amount,
                    phone_number=phone,
                    status="pending",
                )
                Payment.objects.create(
                    order=order,
                    payment_method="MPESA",
                    phone_number=phone,
                    checkout_request_id=result["CheckoutRequestID"],
                    status="pending",
                )
                return redirect('payments:mpesa_waiting', order_id=order.id)
            else:
                error = result.get("errorMessage") or result.get("ResponseDescription", "STK Push failed. Try again.")
                messages.error(request, error)
                return redirect('payments:payment_page', order_id=order.id)

        elif method == "PAYSTACK":
            # Paystack needs an email address for every transaction.
            email = request.POST.get("email", "").strip()
            try:
                validate_email(email)
            except ValidationError:
                messages.error(request, "Please enter a valid email address to pay with Paystack.")
                return redirect('payments:payment_page', order_id=order.id)

            amount = order.total_price()
            if amount <= 0:
                messages.error(request, "This order has no amount to pay.")
                return redirect('payments:payment_page', order_id=order.id)

            # Unique per attempt, so a retry never reuses an old checkout session.
            reference = f"FW-{order.id}-{uuid.uuid4().hex[:12]}"
            callback_url = request.build_absolute_uri(reverse('payments:paystack_callback'))

            try:
                data = paystack.initialize_transaction(
                    email=email,
                    amount=amount,
                    reference=reference,
                    callback_url=callback_url,
                    metadata={"order_id": order.id, "customer": order.customer_name},
                )
            except paystack.PaystackError as e:
                print(f"[PAYSTACK ERROR] {e}")
                messages.error(request, f"Paystack error: {e}")
                return redirect('payments:payment_page', order_id=order.id)

            Payment.objects.create(
                order=order,
                payment_method="PAYSTACK",
                phone_number=order.phone_number,
                checkout_request_id=reference,
                status="pending",
            )
            # Send the customer to Paystack's hosted checkout (card or M-Pesa).
            return redirect(data["authorization_url"])

    return render(request, "payments/payment_page.html", {
        "order": order,
        "customer_name": order.customer_name,
        "phone": order.phone_number,
    })


def receipt(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    payment = order.payment_set.order_by('-id').first()
    return render(request, "payments/receipt.html", {
        "order": order,
        "payment": payment,
    })


def mpesa_waiting(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    return render(request, "payments/mpesa_wait.html", {"order": order})


def mpesa_status(request, order_id):
    # If any attempt for this order succeeded (even an earlier one that was
    # confirmed late), report success rather than only looking at the latest attempt.
    succeeded = MpesaPayment.objects.filter(order_id=order_id, status="success").order_by("-created_at").first()
    if succeeded:
        return JsonResponse({
            "status": succeeded.status,
            "receipt": succeeded.mpesa_receipt_number or ""
        })

    payment = MpesaPayment.objects.filter(order_id=order_id).order_by("-created_at").first()
    if not payment:
        return JsonResponse({"status": "pending"})
    return JsonResponse({
        "status": payment.status,
        "receipt": payment.mpesa_receipt_number or ""
    })

# ───────────────────────────── Paystack ─────────────────────────────

def _confirm_paystack_payment(payment):
    """
    Ask Paystack for the real result of a payment and update our record.
    Never trust the redirect or the webhook body on its own: only this server-to-server
    check (status + amount + currency) is allowed to mark an order as paid.
    Returns "paid", "failed" or "pending". Raises paystack.PaystackError if Paystack
    can't be reached.
    """
    if payment.status == "paid":
        return "paid"

    data = paystack.verify_transaction(payment.checkout_request_id)
    remote_status = data.get("status")

    with transaction.atomic():
        # Lock the row so the callback and the webhook can't both process it.
        locked = Payment.objects.select_for_update().select_related("order").get(pk=payment.pk)
        if locked.status == "paid":
            return "paid"

        if remote_status == "success":
            expected_amount = paystack.to_subunit(locked.order.total_price())
            expected_currency = getattr(settings, "PAYSTACK_CURRENCY", "KES")
            if data.get("amount") != expected_amount or data.get("currency") != expected_currency:
                print(
                    f"[PAYSTACK] AMOUNT MISMATCH for {locked.checkout_request_id}: "
                    f"paid {data.get('amount')} {data.get('currency')}, "
                    f"expected {expected_amount} {expected_currency}"
                )
                locked.status = "failed"
                locked.save()
                return "failed"
            locked.status = "paid"
            locked.save()
            return "paid"

        if remote_status in ("failed", "abandoned", "reversed"):
            locked.status = "failed"
            locked.save()
            return "failed"

    return "pending"


def paystack_callback(request):
    """Where Paystack sends the customer back after checkout (?reference=...)."""
    reference = request.GET.get("reference") or request.GET.get("trxref") or ""
    payment = None
    if reference:
        payment = (
            Payment.objects.filter(payment_method="PAYSTACK", checkout_request_id=reference)
            .select_related("order")
            .first()
        )
    if not payment:
        return HttpResponse("Unknown payment reference.", status=404)

    try:
        result = _confirm_paystack_payment(payment)
    except paystack.PaystackError as e:
        print(f"[PAYSTACK VERIFY ERROR] {e}")
        messages.error(
            request,
            "We could not confirm your payment right now. If money left your account, "
            "please do not pay again; contact us with your order number.",
        )
        return redirect('payments:payment_page', order_id=payment.order_id)

    if result == "paid":
        return redirect('payments:receipt', order_id=payment.order_id)

    if result == "failed":
        messages.error(request, "Your Paystack payment was not completed. Please try again.")
    else:
        messages.info(request, "Your payment is still being processed. Please refresh this page in a moment.")
    return redirect('payments:payment_page', order_id=payment.order_id)


@csrf_exempt
def paystack_webhook(request):
    """
    Backup confirmation sent by Paystack (e.g. if the customer closes the browser
    before returning to the site). Set the URL in the Paystack dashboard.
    """
    if request.method != "POST":
        return HttpResponse(status=405)

    signature = request.headers.get("X-Paystack-Signature", "")
    if not paystack.signature_is_valid(request.body, signature):
        return HttpResponse(status=401)

    try:
        event = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)

    if event.get("event") == "charge.success":
        reference = (event.get("data") or {}).get("reference", "")
        payment = Payment.objects.filter(
            payment_method="PAYSTACK", checkout_request_id=reference
        ).first()
        if payment:
            try:
                _confirm_paystack_payment(payment)
            except paystack.PaystackError as e:
                print(f"[PAYSTACK WEBHOOK ERROR] {e}")
                return HttpResponse(status=500)  # Paystack will retry later

    return HttpResponse(status=200)
