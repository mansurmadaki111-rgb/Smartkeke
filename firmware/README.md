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

## Setup

1. Arduino IDE > Boards Manager: install **esp8266** (ESP8266 Community). Board: *NodeMCU 1.0 (ESP-12E Module)*.
2. Library Manager: install **MFRC522** (GithubCommunity) and **ArduinoJson** (7.x).
3. Copy `config.h.example` to `config.h` and fill in Wi-Fi, `SERVER_URL`, `DEVICE_ID`, `DEVICE_KEY`.
4. Upload, open Serial Monitor at **115200** baud, line ending **Newline**.

## Using it

- Type `100` + Enter, then tap a card -> **payment** of NGN 100.
- Tap a card without typing an amount -> **registration scan** (only works while the website has a "Register student" session open).
- Type `c` to cancel a typed amount.
