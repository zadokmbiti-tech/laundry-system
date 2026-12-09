# 🧺 FreshWash — Laundry Management System

A full-stack Django web app that takes a laundry business from paper notebooks to a digital workflow: customers place orders online or by **USSD**, pay by **M-Pesa STK Push**, **card / Paystack** or cash, and get **SMS updates**, while staff run the whole operation from a live dashboard.

Built as my final year project (**CIM 428**, BSc ICT Management, Maseno University) for the Kenyan market, where mobile money and feature-phone access are the norm.

[![Live Demo](https://img.shields.io/badge/Live%20Demo-freshwashlaundrysystem.vercel.app-0a1628?style=for-the-badge&logo=vercel)](https://freshwashlaundrysystem.vercel.app)
![Django](https://img.shields.io/badge/Django-6.0-092E20?logo=django&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Neon-4169E1?logo=postgresql&logoColor=white)
![M-Pesa](https://img.shields.io/badge/M--Pesa-Daraja%20API-00A651)
![Paystack](https://img.shields.io/badge/Paystack-card%20%26%20M--Pesa-0BA4DB)
![PWA](https://img.shields.io/badge/PWA-installable-5A0FC8)

> **Demo note:** M-Pesa and SMS run against the **Safaricom Daraja sandbox** and **Africa's Talking sandbox**, and Paystack runs in **Test Mode**, so no real money moves and no real SMS are sent.

---

## 📸 Screenshots

| Home | Place an order |
|---|---|
| ![Home](docs/screenshots/home.png) | ![Order](docs/screenshots/order.png) |

| Staff dashboard | Payment page |
|---|---|
| ![Dashboard](docs/screenshots/dashboard.png) | ![Payment](docs/screenshots/payment.png) |

---

## ✨ Features

### Customers
- **Online ordering:** pick services and quantities, see a live order summary and total, and submit with a validated Kenyan phone number (`07XXXXXXXX`, `01XXXXXXXX` or `+2547XXXXXXXX`).
- **Three ways to pay:**
  - **M-Pesa STK Push:** a prompt appears on the customer's phone.
  - **Card / Paystack:** the customer is sent to Paystack's secure hosted page to pay by card or M-Pesa.
  - **Cash** at the counter.
- **Live payment status:** the M-Pesa waiting page polls the server until the callback confirms the payment, then shows a receipt. If the customer never answers the prompt, the page stops waiting, shows **Payment Not Completed** and offers a **Try Again** button.
- **No double payments:** an order that is already paid goes straight to its receipt, an order with a recent pending STK request goes back to the waiting page, and submit buttons disable on click.
- **SMS notifications** when an order is received and when it is ready for pickup.
- **USSD access:** no smartphone or data needed; customers can order, check status, pay and view prices from any phone.
- **Installable PWA:** add it to a phone's home screen like a native app.

### Staff
- **Secure staff login** and a dashboard showing today's orders, customers, revenue, pending payments and a count of orders in each stage.
- **Order lifecycle management:** `Received → Washing → Drying → Ready for Pickup → Delivered`.
- **Walk-in order entry** for customers who come to the counter.
- **Customer list** with full order history.
- **Reports:** daily, weekly or monthly, with revenue and orders by status, exportable as **CSV**.
- **Payment status controls** to reconcile cash and pending payments.
- **USSD staff menu** (PIN-protected) to view today's orders, update a status and see today's revenue from a basic phone.

---

## 🏗️ Architecture

```mermaid
flowchart LR
    C[Customer<br/>Browser / PWA] -->|HTTPS| V[Django on Vercel]
    U[Customer<br/>Feature phone] -->|USSD| AT[Africa's Talking]
    AT -->|callback| V
    S[Staff<br/>Dashboard] -->|HTTPS| V
    V -->|STK Push| D[Safaricom Daraja API]
    D -->|payment callback| V
    V -->|initialize / verify| P[Paystack API]
    P -->|webhook| V
    V -->|SMS| AT
    V <-->|SQL| N[(PostgreSQL<br/>Neon)]
```

### Data model

```mermaid
erDiagram
    SERVICE ||--o{ ORDERITEM : "is ordered as"
    ORDER   ||--|{ ORDERITEM : contains
    ORDER   ||--o{ PAYMENT   : "paid by"
    ORDER   ||..o{ MPESAPAYMENT : "tracked by"
    USER    ||--o| STAFFPROFILE : has

    SERVICE { string name  text description decimal price }
    ORDER { string customer_name  string phone_number  string status  datetime created_at }
    ORDERITEM { int quantity  decimal price }
    PAYMENT { string payment_method  string status  string checkout_request_id }
    MPESAPAYMENT { string checkout_request_id  string mpesa_receipt_number  string status  string result_desc }
```

`Payment.payment_method` is one of `MPESA`, `CASH` or `PAYSTACK`. For M-Pesa, `checkout_request_id` holds Safaricom's `CheckoutRequestID`; for Paystack it holds the Paystack transaction reference.

### Apps

| App | Responsibility |
|---|---|
| `orders` | Customer ordering, order detail, SMS helpers |
| `services` | Service catalogue and pricing |
| `payments` | M-Pesa STK Push, Paystack checkout, callbacks and webhooks, cash payments, receipts |
| `staff` | Staff auth, dashboard, order updates, customers, reports |
| `ussd` | Africa's Talking USSD menu for customers and staff |
| `accounts` | Account scaffolding |

---

## 💳 How the M-Pesa flow works

1. The customer chooses **M-Pesa** on the payment page.
2. The server requests an OAuth token from Daraja and sends an **STK Push** for the order total.
3. A `Payment` (pending) and an `MpesaPayment` record are created, keyed by Safaricom's `CheckoutRequestID`.
4. The customer enters their PIN on their phone.
5. Safaricom calls `POST /payments/mpesa/callback/` with the result; the server matches it by `CheckoutRequestID` and records the receipt number, or the failure reason.
6. Meanwhile the waiting page polls `GET /payments/mpesa/status/<order_id>/` and redirects to the receipt once it reads *paid*. If no result arrives before the page's timeout, it shows **Payment Not Completed** with a Try Again button.

## 💳 How the Paystack flow works

1. The customer chooses **Pay with Card (Paystack)** and enters an email address (Paystack requires one for every transaction).
2. The server calls Paystack's *initialize* endpoint with the order total (converted from KES to the smallest currency unit) and a callback URL, stores the returned reference in `Payment.checkout_request_id`, and redirects the customer to Paystack's hosted checkout.
3. After paying, the customer is sent back to `GET /payments/paystack/callback/?reference=...`.
4. The server **verifies the transaction with Paystack** and only marks the order paid if the status, amount and currency all match the order. The browser redirect alone is never trusted.
5. As a backup, Paystack also calls `POST /payments/paystack/webhook/` (for example if the customer closes the browser before returning). The webhook checks the `X-Paystack-Signature` HMAC and then runs the same verification step.

---

## 🧰 Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12, Django 6 |
| Database | PostgreSQL (Neon, serverless) via `dj-database-url` |
| Frontend | Django templates, HTML, CSS, vanilla JavaScript |
| Payments | M-Pesa Daraja STK Push, Paystack (hosted checkout, verify API, webhooks) |
| SMS / USSD | Africa's Talking |
| Static files | WhiteNoise |
| PWA | `django-pwa`, service worker |
| Hosting | Vercel (serverless Python) |
| Config | `python-decouple` (12-factor environment variables) |

---

## 🚀 Run it locally

**Prerequisites:** Python 3.12+, a PostgreSQL database (a free [Neon](https://neon.tech) project works), and sandbox credentials for [Daraja](https://developer.safaricom.co.ke) and [Africa's Talking](https://africastalking.com). For card payments, a [Paystack](https://paystack.com) account (Test Mode keys are enough).

```bash
git clone https://github.com/zadokmbiti-tech/laundry-system.git
cd laundry-system

python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # macOS / Linux

pip install -r requirements.txt
```

Create a `.env` file in the project root:

```env
SECRET_KEY=change-me-to-a-long-random-string
DEBUG=True
DATABASE_URL=postgresql://user:password@host/dbname

MPESA_ENV=sandbox
MPESA_CONSUMER_KEY=your_daraja_consumer_key
MPESA_CONSUMER_SECRET=your_daraja_consumer_secret
MPESA_SHORTCODE=174379
MPESA_PASSKEY=your_daraja_passkey
MPESA_CALLBACK_URL=https://<your-public-url>/payments/mpesa/callback/

PAYSTACK_SECRET_KEY=sk_test_your_paystack_secret_key
PAYSTACK_CURRENCY=KES

AT_USERNAME=sandbox
AT_API_KEY=your_africastalking_api_key
OWNER_PHONE=07XXXXXXXX
USSD_STAFF_PIN=choose-a-staff-pin
```

Then:

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open <http://127.0.0.1:8000>. Staff sign in at `/staff/login/`.

> **Testing callbacks locally:** Safaricom and Paystack must be able to reach your machine, so expose it with a tunnel such as [ngrok](https://ngrok.com), set `MPESA_CALLBACK_URL` to the public address and use the same address for the Paystack webhook.

### Environment variables

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | Django secret key |
| `DEBUG` | `True` locally, **`False`** in production |
| `DATABASE_URL` | PostgreSQL connection string |
| `MPESA_ENV` | `sandbox` or `production` |
| `MPESA_CONSUMER_KEY` / `MPESA_CONSUMER_SECRET` | Daraja app credentials |
| `MPESA_SHORTCODE` / `MPESA_PASSKEY` | Lipa Na M-Pesa Online credentials |
| `MPESA_CALLBACK_URL` | Public URL Safaricom posts payment results to |
| `PAYSTACK_SECRET_KEY` | Paystack secret key (`sk_test_...` in Test Mode, `sk_live_...` in production). Never commit it. |
| `PAYSTACK_CURRENCY` | Currency sent to Paystack and checked on verification (default `KES`) |
| `AT_USERNAME` / `AT_API_KEY` | Africa's Talking credentials |
| `OWNER_PHONE` | Number that receives owner alerts |
| `USSD_STAFF_PIN` | PIN that unlocks the USSD staff menu |

---

## ☁️ Deployment (Vercel)

1. Push the repo to GitHub and import it in Vercel (root directory `./`).
2. Add the environment variables above (including `PAYSTACK_SECRET_KEY`), with `DEBUG=False`. Environment variables only apply to new deployments, so redeploy after changing them.
3. Deploy. `vercel.json` routes all traffic to `laundry/wsgi.py`, and WhiteNoise serves static files straight from the app, so no `collectstatic` step is needed.
4. Set `MPESA_CALLBACK_URL` to `https://<your-app>.vercel.app/payments/mpesa/callback/` and redeploy. If you use Africa's Talking USSD, point its callback URL at the same domain.
5. In the Paystack dashboard (Settings → API Keys & Webhooks), set the webhook URL to `https://<your-app>.vercel.app/payments/paystack/webhook/`.

Production hardening already in place: restricted `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`, secure cookies, HSTS, the proxy SSL header for Vercel, server-side verification of every Paystack payment, and webhook signature checks.

> **Heads up:** this is a PWA with a service worker. After a deploy, if a page still looks old, hard refresh (Ctrl+Shift+R) or clear site data in the browser's developer tools.

---

## 🗂️ Project structure

```
├── accounts/            # Account scaffolding
├── laundry/             # Project config: settings, urls, wsgi, home template
├── orders/              # Orders, order items, SMS helpers
├── payments/            # M-Pesa STK Push, Paystack, callbacks, receipts
│   ├── mpesa.py         # Daraja API helpers
│   ├── paystack.py      # Paystack API wrapper (initialize, verify, webhook signature)
│   └── templates/payments/   # Payment page, M-Pesa waiting page, receipts
├── services/            # Service catalogue
├── staff/               # Staff login, dashboard, reports
├── ussd/                # Africa's Talking USSD menu
├── static/              # Static assets
├── serviceworker.js     # PWA service worker
├── vercel.json          # Vercel routing
├── requirements.txt
└── manage.py
```

---

## 🛣️ Roadmap

- [x] Move the USSD staff PIN into an environment variable
- [x] Card / Paystack payments with server-side verification and webhooks
- [ ] Verify M-Pesa callbacks with a shared secret token
- [ ] Switch Paystack from Test Mode to live keys once the business account is activated
- [ ] Customer order tracking by order number
- [ ] Automated tests for order, payment and USSD flows
- [ ] Switch Daraja and Africa's Talking from sandbox to production
- [ ] Persist uploaded media to object storage (S3 / Cloudinary)

---

## 🎓 Academic context

Final year project for **CIM 428**, BSc ICT Management, Maseno University. The Daraja integration pattern built here is the foundation for my later point-of-sale and fintech projects.

---

## 👤 Author

**Zadok Mutethia Mbiti**
BSc ICT Management, Maseno University (2026)
Full-stack developer building fintech and SaaS tools for Kenya (Python, Django, FastAPI, PostgreSQL, M-Pesa Daraja).

- GitHub: [@zadokmbiti-tech](https://github.com/zadokmbiti-tech)
- LinkedIn: Zadok Mutethia (add your profile link here)

---

<sub>Built with ☕ in Kenya.</sub>