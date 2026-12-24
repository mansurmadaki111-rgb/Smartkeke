# Firmware (ESP8266 + MFRC522)

## Wiring (NodeMCU)

| RC522 pin | NodeMCU pin |
|-----------|-------------|
| SDA (SS)  | D2 |
| SCK       | D5 |
| MOSI      | D7 |
| MISO      | D6 |
| RST       | D1 |
| 3.3V      | 3V3 (never 5V) |
| GND       | G |

Optional LEDs (each with a 220 ohm resistor to GND): green on D0, red on D4.
Pins are `#define`s at the top of `smartkeke_terminal.ino` if you want to change them.

## Install

1. Arduino IDE > Boards Manager: install **esp8266** (ESP8266 Community). Board: *NodeMCU 1.0 (ESP-12E Module)*.
2. Library Manager: install **MFRC522** (GithubCommunity) and **ArduinoJson** (7.x).
3. Open `smartkeke_terminal/smartkeke_terminal.ino`, upload.
4. Serial Monitor: **115200** baud, line ending **Newline**.

There is no `config.h`. Wi-Fi, backend address and the pairing code are entered through the setup portal.

## First setup (AP + Station mode)

1. On first boot (or any time you type `setup` in the Serial Monitor) the ESP8266 starts a hotspot:
   - Name: **SmartKeke-Setup**
   - Password: **smartkeke1**
2. Connect your phone to it. The setup page opens by itself, or browse to `http://192.168.4.1`.
3. Pick your Wi-Fi, type its password, then fill in:
   - **Backend address**: the laptop running Django, e.g. `http://192.168.1.10:8000`
   - **Pairing code**: the 8 digits shown on the website after **Devices > Add device**
4. **Save and restart**. The terminal joins your Wi-Fi (Station mode, hotspot gone), trades the code for its
   Device ID and secret key, and stores them in flash. You never type the long key.

Pairing code: 8 digits, valid 15 minutes, works once. Wrong/expired/used codes print a clear message in the
Serial Monitor. To pair again (new Wi-Fi, new backend, replaced terminal) create a new code on the website and
type `setup`.

Settings are kept in flash and survive power cuts. If the saved Wi-Fi cannot be reached, the portal
opens again (the red LED blinks) and re-tries the saved Wi-Fi after 3 minutes.

## Using it

- Type `100` + Enter, then tap a card -> **payment** of NGN 100.
- Tap a card without typing an amount -> **registration scan** (only works while the website has a "Register student" session open).
- `c` cancels a typed amount, `setup` opens the portal, `status` shows the saved settings.
