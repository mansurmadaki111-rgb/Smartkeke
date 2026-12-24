# SmartKeke

RFID-based cashless transportation payment system for university campuses (Keke Napep rides).

A student taps a registered RFID card on a terminal in the Keke. The terminal (ESP8266 + MFRC522) asks the backend (Django) to subtract the fare from the student's wallet. The card holds no money, only an ID; the balance lives on the server.

**Status: v0.1 test version, fake money, local network only.**

## Repo layout

```
smartkeke/
  firmware/   ESP8266 code (Arduino IDE)            -> owner: hardware developer
  backend/    Django + DRF backend (ready to run)   -> owner: backend developer
  docs/
    API_SPEC.md          the contract between firmware and backend
```

## Setting up a terminal (pairing)

```
Website (staff)                    ESP8266 terminal                    Backend
---------------                    ----------------                    -------
Devices > Add device  ----------------------------------------------> device SK-001 (PENDING) + 8-digit code
shows code 1234 5678
                                   hotspot "SmartKeke-Setup" (AP+STA)
                                   phone: Wi-Fi + backend address + code
                                   restart, join Wi-Fi (Station)
                                   POST /api/device/activate/ -------> code valid? generate secret key
                                   saves device id + key  <----------- {"device_id","device_key"}
                                   from now on every request carries X-Device-Key
```

## The test flow

```
Website (staff)                 ESP8266 terminal                 Backend
---------------                 ----------------                 -------
Register student  ------------------------------------------->  opens 120 s session
                                tap card (no amount typed) --->  POST /api/device/scan/
                                                                 card linked, student ACTIVE, wallet 0
Fund account (type amount) ---------------------------------->  balance += amount

                                type 100 + Enter, tap card --->  POST /api/device/pay/
                                                                 find card, check balance,
                                                                 subtract, save transaction
                                prints new balance      <------  {"status":"success","balance":1900}
```

## Quick start

**Backend developer**
1. Open `backend/README.md` and follow the setup (venv, `pip install -r requirements.txt`, `migrate`, `createsuperuser`).
2. Run `python manage.py runserver 0.0.0.0:8000` and open the website in a browser.
3. Open **Devices > Add device** and give the 8-digit pairing code to whoever sets up the terminal.
4. Run `python manage.py test` to confirm everything passes.

**Hardware developer**
1. Follow `firmware/README.md` (wiring, libraries, `config.h`).
2. Upload, open Serial Monitor (115200), complete the setup portal with the pairing code, then type an amount and tap a card.

## Roadmap

- Phase 1: this test (serial monitor, fake wallet)
- Phase 2: 4x4 keypad for the operator, status LEDs, optional display
- Phase 3: payment provider integration (virtual accounts, webhooks, operator payouts)
- Phase 4: HTTPS, SMS notifications, GSM connectivity for vehicles, authenticated cards
- Phase 5: university pilot

## Security notes

- Never commit `config.h` (Wi-Fi password, device key). It is in `.gitignore`.
- A card UID alone is not a secret. Production needs cryptographically authenticated cards.
- Confirm licensing and fund-holding rules with the payment provider before handling real money.
