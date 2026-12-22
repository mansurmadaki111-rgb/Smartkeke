/*
 * SmartKeke Terminal - TEST VERSION
 * Board : ESP8266 (NodeMCU)      Reader: MFRC522 (RC522)
 *
 * How it works (no screen, no keypad yet - everything through the Serial Monitor):
 *   1) Type an amount (e.g. 100) and press Enter  -> terminal waits for a card
 *      Tap a registered card                       -> PAYMENT request  (POST /api/device/pay/)
 *   2) Tap a card WITHOUT typing an amount         -> REGISTRATION scan (POST /api/device/scan/)
 *      (the backend must have a "Register student" session open)
 *
 * Serial Monitor settings: 115200 baud, line ending = "Newline" or "Both NL & CR".
 *
 * Libraries (Arduino IDE > Library Manager):
 *   - MFRC522 by GithubCommunity
 *   - ArduinoJson by Benoit Blanchon (version 7.x)
 *   ESP8266 board package: Boards Manager > "esp8266" by ESP8266 Community
 */

#include <ESP8266WiFi.h>
#include <ESP8266HTTPClient.h>
#include <WiFiClient.h>
#include <SPI.h>
#include <MFRC522.h>
#include <ArduinoJson.h>
#include <EEPROM.h>
#include "config.h"

// ---------------- Pins (NodeMCU labels) ----------------
// RC522 -> NodeMCU:  SDA(SS)=D2  SCK=D5  MOSI=D7  MISO=D6  RST=D1  3.3V=3V3  GND=G
#define SS_PIN     D2
#define RST_PIN    D1
#define LED_GREEN  D0   // LED + 220 ohm resistor to GND (optional)
#define LED_RED    D4   // LED + 220 ohm resistor to GND (optional)

MFRC522 rfid(SS_PIN, RST_PIN);

long pendingAmount = 0;          // 0 = no payment waiting -> next tap is a registration scan
unsigned long pendingSince = 0;
String lineBuf = "";

// ---------------- Small helpers ----------------
void setLed(uint8_t pin, bool on) { digitalWrite(pin, on ? HIGH : LOW); }

void flash(uint8_t pin, unsigned int ms) {
  setLed(pin, true);
  delay(ms);
  setLed(pin, false);
}

// Counter kept in EEPROM so transaction references stay unique even after a reboot.
uint32_t nextCounter() {
  uint32_t c = 0;
  EEPROM.get(0, c);
  if (c == 0xFFFFFFFF) c = 0;   // fresh flash
  c++;
  EEPROM.put(0, c);
  EEPROM.commit();
  return c;
}

// ---------------- Wi-Fi ----------------
void connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("Connecting to Wi-Fi");
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("Wi-Fi connected. ESP8266 IP: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("Wi-Fi FAILED. Check WIFI_SSID / WIFI_PASS in config.h");
  }
}

bool ensureWiFi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  Serial.println("Wi-Fi lost, reconnecting...");
  connectWiFi();
  return WiFi.status() == WL_CONNECTED;
}

// ---------------- HTTP ----------------
// Returns the HTTP status code (or a negative number if the server could not be reached).
// The JSON body of the reply (if any) is put in `response`.
int postJson(const String &path, const String &body, String &response) {
  WiFiClient client;
  HTTPClient http;
  String url = String(SERVER_URL) + path;

  if (!http.begin(client, url)) return -1;
  http.setTimeout(8000);
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-Key", DEVICE_KEY);

  int code = http.POST(body);
  if (code > 0) response = http.getString();
  http.end();
  return code;
}

// ---------------- RFID ----------------
bool readCard(String &uid) {
  if (!rfid.PICC_IsNewCardPresent()) return false;
  if (!rfid.PICC_ReadCardSerial()) return false;

  uid = "";
  for (byte i = 0; i < rfid.uid.size; i++) {
    char b[3];
    snprintf(b, sizeof(b), "%02X", rfid.uid.uidByte[i]);
    uid += b;
  }
  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();
  return true;
}

// ---------------- Registration scan ----------------
void registerScan(const String &uid) {
  JsonDocument doc;
  doc["device_id"] = DEVICE_ID;
  doc["card_uid"]  = uid;
  String body;
  serializeJson(doc, body);

  String resp;
  int code = -1;
  for (int attempt = 1; attempt <= 2; attempt++) {
    code = postJson("/api/device/scan/", body, resp);
    if (code > 0 && code < 500) break;
    Serial.printf("No good reply (code %d), retry %d/2\n", code, attempt);
    delay(800);
  }

  Serial.println("---- REGISTRATION ----");
  if (code <= 0) {
    Serial.println("Could not reach the server. Is it running on 0.0.0.0:8000 and is SERVER_URL correct?");
    flash(LED_RED, 1000);
    return;
  }

  JsonDocument out;
  if (deserializeJson(out, resp)) {
    Serial.printf("HTTP %d, unreadable reply: %s\n", code, resp.c_str());
    flash(LED_RED, 1000);
    return;
  }

  const char *status = out["status"] | "unknown";
  if (strcmp(status, "registered") == 0) {
    Serial.printf("CARD REGISTERED to: %s\n", (const char *)(out["student"] | "?"));
    flash(LED_GREEN, 1000);
  } else if (strcmp(status, "no_pending_registration") == 0) {
    Serial.println("No registration open. Click 'Register student' on the website first,");
    Serial.println("or type an amount first if you wanted to PAY.");
    flash(LED_RED, 1000);
  } else if (strcmp(status, "card_already_registered") == 0) {
    Serial.println("This card is already registered to a student.");
    flash(LED_RED, 1000);
  } else if (strcmp(status, "device_unauthorized") == 0) {
    Serial.println("Backend rejected the device key. Check DEVICE_ID / DEVICE_KEY in config.h");
    flash(LED_RED, 1000);
  } else {
    Serial.printf("HTTP %d, status=%s\n", code, status);
    flash(LED_RED, 1000);
  }
}

// ---------------- Payment ----------------
void payWithCard(const String &uid, long amount) {
  // One reference per payment ATTEMPT. Retries below reuse it, so the backend can never charge twice.
  String reference = String(DEVICE_ID) + "-" + String(ESP.getChipId(), HEX) + "-" + String(nextCounter());

  JsonDocument doc;
  doc["device_id"] = DEVICE_ID;
  doc["card_uid"]  = uid;
  doc["amount"]    = amount;
  doc["reference"] = reference;
  String body;
  serializeJson(doc, body);

  String resp;
  int code = -1;
  for (int attempt = 1; attempt <= 3; attempt++) {
    code = postJson("/api/device/pay/", body, resp);
    if (code > 0 && code < 500) break;   // got a real answer from the backend
    Serial.printf("No good reply (code %d), retry %d/3 with the SAME reference\n", code, attempt);
    delay(1000);
  }

  Serial.println("---- PAYMENT ----");
  Serial.printf("Reference: %s\n", reference.c_str());
  if (code <= 0) {
    Serial.println("Could not reach the server. Payment NOT confirmed. Check the balance on the website before retrying.");
    flash(LED_RED, 1000);
    return;
  }

  JsonDocument out;
  if (deserializeJson(out, resp)) {
    Serial.printf("HTTP %d, unreadable reply: %s\n", code, resp.c_str());
    flash(LED_RED, 1000);
    return;
  }

  const char *status = out["status"] | "unknown";
  if (strcmp(status, "success") == 0) {
    Serial.println("PAYMENT SUCCESSFUL");
    Serial.printf("Amount : NGN %ld\n", (long)(out["amount"] | 0));
    Serial.printf("Balance: NGN %ld\n", (long)(out["balance"] | 0));
    flash(LED_GREEN, 1000);
  } else if (strcmp(status, "card_not_registered") == 0) {
    Serial.println("DECLINED: card is not registered.");
    flash(LED_RED, 1000);
  } else if (strcmp(status, "insufficient_funds") == 0) {
    Serial.printf("DECLINED: insufficient funds. Balance: NGN %ld\n", (long)(out["balance"] | 0));
    flash(LED_RED, 1000);
  } else if (strcmp(status, "student_inactive") == 0 || strcmp(status, "card_blocked") == 0) {
    Serial.printf("DECLINED: %s\n", status);
    flash(LED_RED, 1000);
  } else if (strcmp(status, "device_unauthorized") == 0 || strcmp(status, "device_inactive") == 0) {
    Serial.printf("Backend rejected this device (%s). Check DEVICE_ID / DEVICE_KEY.\n", status);
    flash(LED_RED, 1000);
  } else {
    Serial.printf("HTTP %d, status=%s\n", code, status);
    flash(LED_RED, 1000);
  }
}

// ---------------- Serial Monitor input ----------------
void processLine(String line) {
  line.trim();
  if (line.length() == 0) return;

  if (line.equalsIgnoreCase("c") || line == "0") {
    pendingAmount = 0;
    Serial.println("Cancelled. Next tap = registration scan.");
    return;
  }

  for (unsigned int i = 0; i < line.length(); i++) {
    if (!isDigit(line[i])) {
      Serial.println("Type a whole number for the fare (e.g. 100), or 'c' to cancel.");
      return;
    }
  }

  long amount = line.toInt();
  if (amount <= 0 || amount > MAX_AMOUNT) {
    Serial.printf("Amount must be between 1 and %d.\n", MAX_AMOUNT);
    return;
  }

  pendingAmount = amount;
  pendingSince = millis();
  Serial.printf("Fare set to NGN %ld. TAP THE STUDENT CARD now (type 'c' to cancel).\n", amount);
}

void handleSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (lineBuf.length() > 0) {
        processLine(lineBuf);
        lineBuf = "";
      }
    } else if (lineBuf.length() < 12) {
      lineBuf += c;
    }
  }
}

// ---------------- Arduino entry points ----------------
void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println();
  Serial.println("=== SmartKeke Terminal (test) ===");

  pinMode(LED_GREEN, OUTPUT);
  pinMode(LED_RED, OUTPUT);
  setLed(LED_GREEN, false);
  setLed(LED_RED, false);

  EEPROM.begin(16);
  SPI.begin();
  rfid.PCD_Init();
  Serial.print("RC522 firmware version: 0x");
  Serial.println(rfid.PCD_ReadRegister(MFRC522::VersionReg), HEX);

  connectWiFi();

  Serial.println();
  Serial.println("Type an amount + Enter, then tap a card to PAY.");
  Serial.println("Tap a card with no amount typed to REGISTER it (after clicking Register student).");
}

void loop() {
  handleSerial();

  if (pendingAmount > 0 && millis() - pendingSince > PENDING_TIMEOUT_MS) {
    pendingAmount = 0;
    Serial.println("Timed out waiting for a card. Amount cancelled.");
  }

  String uid;
  if (!readCard(uid)) return;

  Serial.println();
  Serial.print("Card UID: ");
  Serial.println(uid);

  if (!ensureWiFi()) {
    Serial.println("No Wi-Fi, cannot reach backend.");
    flash(LED_RED, 1000);
    return;
  }

  if (pendingAmount > 0) {
    long amount = pendingAmount;
    pendingAmount = 0;           // one typed amount = one payment attempt
    payWithCard(uid, amount);
  } else {
    registerScan(uid);
  }

  delay(1200);                    // avoid reading the same tap twice
}
