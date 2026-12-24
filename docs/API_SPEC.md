# SmartKeke API Specification (test version v0.1)

This is the contract between the **ESP8266 terminal** (firmware) and the **Django backend**.
The firmware already follows it. The backend must not change field names, status strings or HTTP codes.

## 1. Conventions

- Base URL (local test): `http://<laptop-LAN-IP>:8000`
- All bodies and replies are JSON (`Content-Type: application/json`).
- Device requests carry the header `X-Device-Key: <device key>`.
- Money is a **whole number of naira** (`100` = NGN 100). Never floats.
- `card_uid` is the RFID UID as **uppercase hex, no separators** (example: `04A1B2C3`).
- Every reply has a `"status"` string. The firmware decides what to do from `status`.
- Test mode: HTTP (not HTTPS) on the local network, fake money only.

## 2. Data models

| Model | Fields |
|---|---|
| Student | `student_id` (unique), `full_name`, `status` (`PENDING_CARD`, `ACTIVE`, `BLOCKED`), `account_number` (fake unique 10-digit number for now; later replaced by a payment-provider virtual account), `created_at` |
| Card | `uid` (unique), `student` (one active card per student in v0.1), `status` (`ACTIVE`, `BLOCKED`), `registered_at` |
| Wallet | `student` (one-to-one), `balance` (non-negative integer) |
| Transaction | `reference` (string), `type` (`FUND`, `PAYMENT`), `student`, `device` (nullable), `amount`, `balance_after`, `status` (`SUCCESS`, `FAILED`), `failure_reason`, `response_snapshot` (JSON of the reply sent to the device), `created_at` |
| Device | `device_id` (unique, e.g. `SK-001`), `key_hash` (store a hash, never the plain key), `status` (`ACTIVE`, `DISABLED`), `last_seen` |
| RegistrationSession | `student`, `status` (`WAITING`, `DONE`, `EXPIRED`), `expires_at` (120 seconds after creation), `device` (nullable) |

`reference` must be unique **among SUCCESS payments** (conditional unique constraint). Failed attempts are logged but do not block a later retry.

## 3. Device endpoints (called by the ESP8266)

### 3.1 `POST /api/device/scan/` - registration scan

Request:
```json
{ "device_id": "SK-001", "card_uid": "04A1B2C3" }
```

| Situation | HTTP | Reply |
|---|---|---|
| A WAITING session exists, card is new | 201 | `{"status":"registered","student":"Mansur"}` |
| No WAITING (unexpired) session | 409 | `{"status":"no_pending_registration"}` |
| Card UID already registered | 409 | `{"status":"card_already_registered"}` |
| Bad/missing device key | 401 | `{"status":"device_unauthorized"}` |
| Device disabled | 403 | `{"status":"device_inactive"}` |

On success: save the Card, set Student to `ACTIVE`, create the Wallet with balance 0, mark the session `DONE`.

### 3.2 `POST /api/device/pay/` - payment

Request:
```json
{ "device_id": "SK-001", "card_uid": "04A1B2C3", "amount": 100, "reference": "SK-001-1a2b3c-000123" }
```

| Situation | HTTP | Reply |
|---|---|---|
| Success | 200 | `{"status":"success","amount":100,"balance":1900}` |
| Same `reference` already succeeded | same as the original | **Return the original reply, do not charge again** |
| Card not registered | 404 | `{"status":"card_not_registered"}` |
| Card blocked | 403 | `{"status":"card_blocked"}` |
| Student not ACTIVE | 403 | `{"status":"student_inactive"}` |
| Balance too low | 402 | `{"status":"insufficient_funds","balance":50}` |
| Amount missing, not an integer, <= 0 or > 5000 | 400 | `{"status":"invalid_amount"}` |
| Bad/missing device key | 401 | `{"status":"device_unauthorized"}` |
| Device disabled | 403 | `{"status":"device_inactive"}` |

Rules for the success path:
1. Run everything inside `transaction.atomic()`.
2. Lock the wallet row with `select_for_update()` so two taps at once cannot overspend.
3. Check, in this order: device key, device active, amount valid, reference not already successful, card exists, card active, student active, balance >= amount.
4. Subtract from the wallet, save a `PAYMENT` Transaction with `balance_after` and `response_snapshot`.
5. Update `device.last_seen` on every authenticated request.

### 3.3 `POST /api/device/activate/` - pairing (replaces typing the long key)

The terminal trades the short code shown on the website for its Device ID and secret key.
No `X-Device-Key` header is needed (the terminal does not have a key yet).

Request:
```json
{ "pairing_code": "12345678", "chip_id": "a1b2c3" }
```

| Situation | HTTP | Reply |
|---|---|---|
| Code valid, unused, not expired | 200 | `{"status":"activated","device_id":"SK-001","device_key":"<long secret>"}` |
| Wrong, malformed, used or expired code | 400 | `{"status":"invalid_code"}` |
| 5 wrong codes from one IP within 15 minutes | 429 | `{"status":"too_many_attempts"}` |

Rules: the code is 8 digits, valid 15 minutes, works once, is stored hashed, and a new code for the
same device cancels older unused ones. Activating generates a **new** key, so re-pairing a device
invalidates its previous key. Spaces and dashes in the code are ignored ("1234 5678" works).
A device is `PENDING` until it is paired; a `PENDING` device cannot call any other device endpoint.

## 4. Staff/website features (used by the person running the demo)

Simple server-rendered pages are fine (Django templates, plain HTML/CSS, a little JavaScript for polling). Staff must log in (Django auth, one admin user from `createsuperuser`).

1. **Register student** page: form with `full_name` and `student_id`. On submit, create Student (`PENDING_CARD`) + RegistrationSession (`WAITING`, expires in 120 s). Show "Waiting for card scan..." and poll `GET /api/students/<id>/registration-status/` every 2 s. When it returns `registered`, show the student's name, account number and balance 0.
2. **Students** page: list with name, student ID, status, account number, card UID, balance, plus a **Fund** button.
3. **Fund account**: type an amount, submit, balance increases, a `FUND` Transaction is saved with a unique reference (`FUND-<uuid>`). Amount must be a positive integer.
4. **Transactions** page: newest first, filter by student, shows type, amount, balance after, status, device, time.
5. **Block / unblock card** button on the student row (lost card).
6. **Devices** page: **Add device** creates `SK-001`, `SK-002`, ... in status `PENDING` and shows the 8-digit
   pairing code **once**. Each device row has **New pairing code / Re-pair** and **Disable / Enable**.

JSON endpoints behind these pages:

| Method + path | Purpose | Reply |
|---|---|---|
| `POST /api/students/` | create student + open registration session | `201 {"id":1,"student_id":"STU0001","status":"PENDING_CARD","session_expires_in":120}` |
| `GET /api/students/` | list | list of students with balance |
| `GET /api/students/<id>/` | one student | student with card and balance |
| `GET /api/students/<id>/registration-status/` | polled by the page | `{"status":"waiting"}`, `{"status":"registered"}` or `{"status":"expired"}` |
| `POST /api/students/<id>/fund/` | add money | `200 {"status":"success","balance":2000}` |
| `GET /api/transactions/?student=<id>` | history | list |
| `GET /api/devices/` | list devices | list with status and last seen |
| `POST /api/devices/` | create device (body `{"operator_name": "..."}`) | `201 {"device_id":"SK-001","status":"PENDING","pairing_code":"12345678","expires_in_minutes":15}` |
| `POST /api/devices/<id>/pairing-code/` | new code for an existing device | `{"device_id":"SK-001","pairing_code":"87654321","expires_in_minutes":15}` |

## 5. Device setup in the backend

Normal way: website **Devices > Add device** shows an 8-digit pairing code; type it into the terminal's setup page.
The terminal collects its own key through `/api/device/activate/`. Keys are stored hashed and compared with `hmac.compare_digest`.

Shortcut for tests and curl: `python manage.py seed_device SK-001` creates an ACTIVE device and prints its key once.

## 6. Test checklist (every item must work)

1. Register student -> scan new card -> student becomes ACTIVE, wallet = 0.
2. Scan the same card again -> `card_already_registered`.
3. Scan a card with no open session -> `no_pending_registration`.
4. Session older than 120 s -> `no_pending_registration`, page shows expired.
5. Fund NGN 2000 -> balance 2000.
6. Pay 100 -> `success`, balance 1900.
7. Pay again with the **same reference** -> same reply, balance still 1900.
8. Pay 5000 with balance 1900 -> `insufficient_funds`.
9. Unknown card -> `card_not_registered`.
10. Blocked card -> `card_blocked`.
11. Wrong device key -> 401 `device_unauthorized`.
12. Two simultaneous payments cannot take the balance below zero.
13. Add device -> code works once -> terminal receives id + key -> key authenticates payments.
14. Wrong/expired/used code -> `invalid_code`; 6th wrong try from one IP -> 429.
15. Re-pairing a device replaces its key; a `PENDING` device cannot call the API.

## 7. Out of scope for v0.1 (later phases)

Real payment provider (Nomba virtual accounts and webhooks), operator wallets and payouts, HTTPS, SMS notifications, keypad/OLED on the terminal, authenticated (cryptographic) cards.
