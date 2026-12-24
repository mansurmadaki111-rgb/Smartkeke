# SmartKeke Backend (test version)

Django 5 + Django REST Framework. SQLite by default (PostgreSQL optional). Fake money only.
It implements `docs/API_SPEC.md` exactly, so the ESP8266 firmware works with it unchanged.

## 1. Setup (about 5 minutes)

```bash
cd backend
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env              # Windows: copy .env.example .env   (optional for local testing)
python manage.py migrate
python manage.py createsuperuser  # this is the staff login for the website
```

### Adding a terminal (no long keys to copy)

1. Log in to the website, open **Devices > Add device**.
2. The page shows an **8-digit pairing code** (valid 15 minutes, works once) and the new Device ID.
3. On the ESP8266's setup page enter Wi-Fi, backend address and that code. The terminal fetches its own
   secret key automatically and saves it.

Lost or replaced terminal? **Devices > Re-pair** gives a new code (the old key stops working after the new code is used).

For curl tests only: `python manage.py seed_device SK-001` creates an active device and prints its key once
(`--reset-key` issues a new one).

## 2. Run it so the ESP8266 can reach it

```bash
python manage.py runserver 0.0.0.0:8000
```

- Laptop and ESP8266 must be on the **same Wi-Fi**.
- Find the laptop IP: `ipconfig` (Windows), `hostname -I` (Linux), `ipconfig getifaddr en0` (macOS).
  The hardware developer sets `SERVER_URL "http://<that-ip>:8000"`.
- Windows: allow Python through the firewall for private networks, or the ESP8266 cannot connect.
- Open `http://<that-ip>:8000/` in a browser and log in with the superuser.

## 3. The demo flow

0. **Devices > Add device**, pair the terminal with the 8-digit code (once per terminal).
1. **Register student** -> type name + student ID -> page says "Waiting for card scan...".
2. On the terminal, do NOT type an amount, just tap the new card -> page flips to "Card registered".
3. **Students** page -> type an amount next to the student -> **Fund**.
4. On the terminal Serial Monitor type `100` + Enter, then tap the card -> payment succeeds,
   the new balance is printed in the Serial Monitor.
5. **Transactions** page shows every attempt, including declined ones.

## 4. Test the API without hardware (curl)

```bash
KEY=<device key>
B=http://127.0.0.1:8000
H="Content-Type: application/json"

# staff (HTTP Basic with the superuser)
curl -u admin:PASSWORD -X POST $B/api/students/ -H "$H" -d '{"full_name":"Mansur","student_id":"STU0001"}'

# pair a terminal: staff creates the device (returns the 8-digit code) ...
curl -u admin:PASSWORD -X POST $B/api/devices/ -H "$H" -d '{"operator_name":"Musa"}'
# ... then the terminal trades the code for its key (no key header needed)
curl -X POST $B/api/device/activate/ -H "$H" -d '{"pairing_code":"12345678"}'

# terminal: registration scan
curl -X POST $B/api/device/scan/ -H "$H" -H "X-Device-Key: $KEY" \
  -d '{"device_id":"SK-001","card_uid":"04A1B2C3"}'

# staff: fund 2000
curl -u admin:PASSWORD -X POST $B/api/students/1/fund/ -H "$H" -d '{"amount":2000}'

# terminal: pay 100
curl -X POST $B/api/device/pay/ -H "$H" -H "X-Device-Key: $KEY" \
  -d '{"device_id":"SK-001","card_uid":"04A1B2C3","amount":100,"reference":"SK-001-test-1"}'
```

Send the last request twice: the balance only drops once (idempotent by `reference`).

## 5. Tests

```bash
python manage.py test
```

Covers the whole checklist in `docs/API_SPEC.md` section 6. One test (parallel payments) needs
row locks and is skipped on SQLite; run it with PostgreSQL by setting `DATABASE_URL`.

## 6. Layout

```
backend/
  config/            settings, urls
  core/
    models.py        Student, Card, Wallet, Device, RegistrationSession, Transaction
    services.py      ALL money logic (atomic, locked, idempotent) - start reading here
    api.py           device endpoints + staff JSON endpoints
    views.py         staff website pages
    templates/       HTML pages
    management/commands/seed_device.py
    tests.py
```

## 7. Notes for later phases

- `Student.account_number` is a fake 10-digit number. Replace it with a payment-provider virtual account (Nomba) in the next phase, and credit wallets from the provider webhook (verify its signature).
- Pairing codes are throttled per IP using Django's in-memory cache. On a real server use a shared cache (Redis) and HTTPS.
- Add operator wallets and payouts, HTTPS, SMS, and block/limit rules per device.
- Never run with `DEBUG=True` and `ALLOWED_HOSTS=*` on a public server.
