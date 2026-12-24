/*
 * SmartKeke Terminal - TEST VERSION 0.3  (setup portal + 8-digit pairing code)
 * Board : ESP8266 (NodeMCU)      Reader: MFRC522 (RC522)
 *
 * FIRST BOOT / NO SETTINGS SAVED
 *   The ESP8266 starts its own hotspot  "SmartKeke-Setup"  (password: smartkeke1)
 *   (AP + Station mode). Connect with your phone, the setup page opens by itself
 *   (or browse to http://192.168.4.1) and ask for:
 *       - your Wi-Fi name + password
 *       - the backend address (the laptop running Django)
 *       - the 8-digit PAIRING CODE shown on the website (Devices > Add device)
 *   After Save the board restarts, joins your Wi-Fi, trades the pairing code for its
 *   Device ID + secret key (nobody has to type the long key) and stores them in flash.
 *
 * NORMAL USE (Serial Monitor, 115200 baud, line ending "Newline")
 *   1) Type an amount (e.g. 100) + Enter, then tap a card  -> PAYMENT       (/api/device/pay/)
 *   2) Tap a card with NO amount typed                      -> REGISTRATION  (/api/device/scan/)
 *   Other commands:  c = cancel amount | setup = open setup portal | status = show settings
 *
 * Libraries (Arduino IDE > Library Manager):
 *   - MFRC522 by GithubCommunity
 *   - ArduinoJson by Benoit Blanchon (version 7.x)
 *   Board package: esp8266 by ESP8266 Community.  Board: NodeMCU 1.0 (ESP-12E Module)
 */

#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <ESP8266HTTPClient.h>
#include <DNSServer.h>
#include <WiFiClient.h>
#include <SPI.h>
#include <MFRC522.h>
#include <ArduinoJson.h>
#include <EEPROM.h>

// ---------------- Pins (NodeMCU labels) ----------------
// RC522 -> NodeMCU:  SDA(SS)=D2  SCK=D5  MOSI=D7  MISO=D6  RST=D1  3.3V=3V3  GND=G
#define SS_PIN     D2
#define RST_PIN    D1
#define LED_GREEN  D0   // LED + 220 ohm resistor to GND (optional)
#define LED_RED    D4   // LED + 220 ohm resistor to GND (optional)

// ---------------- Fixed settings ----------------
const char *AP_SSID = "SmartKeke-Setup";
const char *AP_PASS = "smartkeke1";                 // must be at least 8 characters
const long MAX_AMOUNT = 5000;                       // largest fare you can type
const unsigned long PENDING_TIMEOUT_MS = 30000;     // typed amount expires after 30 s
const unsigned long WIFI_TIMEOUT_MS = 20000;
const unsigned long PORTAL_RETRY_MS = 180000;       // portal re-tries the saved Wi-Fi after 3 min

// ---------------- Saved settings (EEPROM) ----------------
// EEPROM layout: bytes 0-3 = payment counter, bytes 16.. = StoredConfig
struct StoredConfig {
  uint32_t magic;
  char ssid[33];
  char pass[65];
  char serverUrl[100];
  char deviceId[24];
  char deviceKey[64];
  char pairCode[12];       // 8-digit code waiting to be traded for a key (empty once paired)
};
const uint32_t CONFIG_MAGIC = 0x534B4B32;           // "SKK2" (older layouts are ignored)
const int CONFIG_ADDR = 16;

struct Settings {
  String ssid, pass, serverUrl, deviceId, deviceKey, pairCode;
} cfg;
bool hasConfig = false;

MFRC522 rfid(SS_PIN, RST_PIN);
ESP8266WebServer web(80);
DNSServer dns;

long pendingAmount = 0;          // 0 = no payment waiting -> next tap is a registration scan
unsigned long pendingSince = 0;
String lineBuf = "";
String scanOptions = "";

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

String htmlEscape(const String &in) {
  String out;
  for (unsigned int i = 0; i < in.length(); i++) {
    char c = in[i];
    if (c == '&') out += "&amp;";
    else if (c == '<') out += "&lt;";
    else if (c == '>') out += "&gt;";
    else if (c == '"') out += "&quot;";
    else if (c == '\'') out += "&#39;";
    else out += c;
  }
  return out;
}

bool isPaired() { return cfg.deviceId.length() > 0 && cfg.deviceKey.length() > 0; }

// ---------------- Settings storage ----------------
bool loadConfig() {
  StoredConfig s;
  EEPROM.get(CONFIG_ADDR, s);
  if (s.magic != CONFIG_MAGIC) return false;
  s.ssid[32] = s.pass[64] = s.serverUrl[99] = s.deviceId[23] = s.deviceKey[63] = s.pairCode[11] = 0;
  cfg.ssid = s.ssid;
  cfg.pass = s.pass;
  cfg.serverUrl = s.serverUrl;
  cfg.deviceId = s.deviceId;
  cfg.deviceKey = s.deviceKey;
  cfg.pairCode = s.pairCode;
  return cfg.ssid.length() > 0 && cfg.serverUrl.length() > 0;
}

void saveConfig() {
  StoredConfig s;
  memset(&s, 0, sizeof(s));
  s.magic = CONFIG_MAGIC;
  strlcpy(s.ssid, cfg.ssid.c_str(), sizeof(s.ssid));
  strlcpy(s.pass, cfg.pass.c_str(), sizeof(s.pass));
  strlcpy(s.serverUrl, cfg.serverUrl.c_str(), sizeof(s.serverUrl));
  strlcpy(s.deviceId, cfg.deviceId.c_str(), sizeof(s.deviceId));
  strlcpy(s.deviceKey, cfg.deviceKey.c_str(), sizeof(s.deviceKey));
  strlcpy(s.pairCode, cfg.pairCode.c_str(), sizeof(s.pairCode));
  EEPROM.put(CONFIG_ADDR, s);
  EEPROM.commit();
}

void printStatus() {
  Serial.println("---- STATUS ----");
  Serial.printf("Wi-Fi name : %s\n", cfg.ssid.c_str());
  Serial.printf("Backend    : %s\n", cfg.serverUrl.c_str());
  if (isPaired()) Serial.printf("Paired as  : %s (key saved)\n", cfg.deviceId.c_str());
  else Serial.println("Paired as  : NOT PAIRED yet (type 'setup' and enter the pairing code)");
  Serial.printf("Wi-Fi state: %s\n", WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString().c_str() : "not connected");
}

// ---------------- Wi-Fi (Station mode) ----------------
bool connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(cfg.ssid.c_str(), cfg.pass.c_str());
  Serial.print("Connecting to Wi-Fi \"" + cfg.ssid + "\"");
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < WIFI_TIMEOUT_MS) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("Wi-Fi connected. ESP8266 IP: ");
    Serial.println(WiFi.localIP());
    return true;
  }
  Serial.println("Wi-Fi connection FAILED.");
  return false;
}

bool ensureWiFi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  Serial.println("Wi-Fi lost, reconnecting...");
  return connectWiFi();
}

// ---------------- HTTP ----------------
// Returns the HTTP status code (or a negative number if the server could not be reached).
// The JSON body of the reply (if any) is put in `response`.
int postJsonRaw(const String &path, const String &body, String &response, bool withKey) {
  WiFiClient client;
  HTTPClient http;
  String url = cfg.serverUrl + path;

  if (!http.begin(client, url)) return -1;
  http.setTimeout(8000);
  http.addHeader("Content-Type", "application/json");
  if (withKey) http.addHeader("X-Device-Key", cfg.deviceKey);

  int code = http.POST(body);
  if (code > 0) response = http.getString();
  http.end();
  return code;
}

int postJson(const String &path, const String &body, String &response) {
  return postJsonRaw(path, body, response, true);
}

// ---------------- Pairing (trade the 8-digit code for Device ID + key) ----------------
// Returns true if the terminal is paired afterwards.
bool activateDevice() {
  if (cfg.pairCode.length() == 0) return isPaired();

  Serial.println("---- PAIRING ----");
  JsonDocument doc;
  doc["pairing_code"] = cfg.pairCode;
  doc["chip_id"] = String(ESP.getChipId(), HEX);
  String body;
  serializeJson(doc, body);

  String resp;
  int code = postJsonRaw("/api/device/activate/", body, resp, false);
  if (code <= 0) {
    Serial.println("Could not reach the backend to pair. Check the backend address (type 'setup'). The code is kept.");
    flash(LED_RED, 1000);
    return isPaired();
  }

  JsonDocument out;
  if (deserializeJson(out, resp)) {
    Serial.printf("HTTP %d, unreadable reply: %s\n", code, resp.c_str());
    flash(LED_RED, 1000);
    return isPaired();
  }

  const char *status = out["status"] | "unknown";
  if (strcmp(status, "activated") == 0) {
    const char *did = out["device_id"] | "";
    const char *key = out["device_key"] | "";
    if (strlen(did) == 0 || strlen(did) > 23 || strlen(key) == 0 || strlen(key) > 63) {
      Serial.println("Backend sent an unusable device id/key.");
      flash(LED_RED, 1000);
      return isPaired();
    }
    cfg.deviceId = did;
    cfg.deviceKey = key;
    cfg.pairCode = "";
    saveConfig();
    Serial.printf("PAIRED! This terminal is now %s. The secret key was saved automatically.\n", did);
    flash(LED_GREEN, 1000);
    return true;
  }

  // The backend answered but refused: forget the code so it is not retried blindly.
  if (strcmp(status, "invalid_code") == 0) {
    Serial.println("Pairing code is wrong, expired or already used. Create a new one on the website (Devices).");
  } else if (strcmp(status, "too_many_attempts") == 0) {
    Serial.println("Too many wrong codes from this network. Wait 15 minutes, then try again.");
  } else {
    Serial.printf("Pairing refused: HTTP %d, status=%s\n", code, status);
  }
  cfg.pairCode = "";
  saveConfig();
  flash(LED_RED, 1000);
  return isPaired();
}

// ---------------- Setup portal (AP + Station mode) ----------------
void scanNetworks() {
  Serial.println("Scanning for Wi-Fi networks...");
  int n = WiFi.scanNetworks();
  scanOptions = "";
  for (int i = 0; i < n; i++) {
    String name = WiFi.SSID(i);
    if (name.length() == 0) continue;
    scanOptions += "<option value=\"" + htmlEscape(name) + "\">" + htmlEscape(name) +
                   " (" + String(WiFi.RSSI(i)) + " dBm)</option>";
  }
  WiFi.scanDelete();
  Serial.printf("Found %d networks.\n", n);
}

String setupPage(const String &notice) {
  String h = F("<!doctype html><html><head><meta charset=utf-8>"
               "<meta name=viewport content='width=device-width,initial-scale=1'>"
               "<title>SmartKeke Setup</title><style>"
               "body{font-family:sans-serif;max-width:420px;margin:20px auto;padding:0 14px}"
               "label{display:block;margin-top:12px;font-weight:600}"
               "input,select,button{width:100%;padding:10px;margin-top:4px;font-size:16px;box-sizing:border-box}"
               "button{background:#0f766e;color:#fff;border:0;border-radius:6px;margin-top:18px}"
               "small{color:#666}.n{background:#fee;border:1px solid #c33;padding:8px;border-radius:6px}"
               "</style></head><body><h2>SmartKeke terminal setup</h2>");
  if (notice.length()) h += "<p class=n>" + htmlEscape(notice) + "</p>";
  h += F("<form method=POST action=/save>"
         "<label>Wi-Fi network</label><select name=ssid_sel>");
  h += scanOptions.length() ? scanOptions : String(F("<option value=''>(none found - type it below)</option>"));
  h += F("</select><small><a href=/rescan>Scan again</a> (your phone may reconnect for a moment)</small>"
         "<label>Or type the Wi-Fi name</label><input name=ssid_manual placeholder='only if not in the list'>"
         "<label>Wi-Fi password</label><input name=pass type=password placeholder='leave empty for open Wi-Fi'>"
         "<label>Backend address</label><input name=server value='");
  h += htmlEscape(cfg.serverUrl.length() ? cfg.serverUrl : String("http://192.168.1.10:8000"));
  h += F("'><small>The laptop running Django, e.g. http://192.168.1.10:8000</small>"
         "<label>Pairing code (8 digits)</label>"
         "<input name=code inputmode=numeric autocomplete=off maxlength=9 placeholder='");
  h += isPaired() ? "paired - leave empty to keep" : "1234 5678";
  h += F("'><small>");
  h += isPaired() ? String("This terminal is paired as ") + htmlEscape(cfg.deviceId) + ". Only enter a code to pair again."
                  : String("Shown on the website: Devices > Add device.");
  h += F("</small><button type=submit>Save and restart</button></form></body></html>");
  return h;
}

void redirectToPortal() {
  web.sendHeader("Location", String("http://") + WiFi.softAPIP().toString() + "/", true);
  web.send(302, "text/plain", "");
}

void handleRoot() { web.send(200, "text/html", setupPage("")); }

void handleRescan() {
  scanNetworks();
  redirectToPortal();
}

void handleSave() {
  String ssid = web.arg("ssid_manual");
  ssid.trim();
  if (ssid.length() == 0) ssid = web.arg("ssid_sel");
  String pass = web.arg("pass");
  String server = web.arg("server");
  server.trim();
  while (server.endsWith("/")) server.remove(server.length() - 1);

  String code = "";
  String rawCode = web.arg("code");
  for (unsigned int i = 0; i < rawCode.length(); i++) {
    if (rawCode[i] != ' ' && rawCode[i] != '-') code += rawCode[i];   // "1234 5678" -> "12345678"
  }

  String problem = "";
  if (ssid.length() == 0 || ssid.length() > 32) problem = "Choose or type a Wi-Fi name (max 32 characters).";
  else if (pass.length() > 64) problem = "Wi-Fi password is too long.";
  else if (!(server.startsWith("http://") || server.startsWith("https://")) || server.length() > 99)
    problem = "Backend address must start with http:// (example: http://192.168.1.10:8000).";
  else if (code.length() == 0 && !isPaired()) problem = "Enter the 8-digit pairing code from the website (Devices > Add device).";
  else if (code.length() > 0) {
    bool digits = code.length() == 8;
    for (unsigned int i = 0; i < code.length(); i++) {
      if (!isDigit(code[i])) digits = false;
    }
    if (!digits) problem = "The pairing code is exactly 8 digits.";
  }

  if (problem.length()) {
    web.send(400, "text/html", setupPage(problem));
    return;
  }

  cfg.ssid = ssid;
  cfg.pass = pass;
  cfg.serverUrl = server;
  cfg.pairCode = code;          // empty = keep the existing pairing
  saveConfig();

  web.send(200, "text/html",
           F("<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
             "<body style='font-family:sans-serif;max-width:420px;margin:30px auto;padding:0 14px'>"
             "<h2>Saved</h2><p>The terminal is restarting, joining your Wi-Fi and pairing with the backend. "
             "You can close this page.</p></body>"));
  delay(1500);
  ESP.restart();
}

// Blocks until settings are saved (then restarts). If settings already exist, it gives up
// after PORTAL_RETRY_MS and restarts so the saved Wi-Fi is tried again (e.g. router was off).
void startPortal() {
  Serial.println();
  Serial.println("==== SETUP PORTAL ====");

  WiFi.disconnect();
  WiFi.mode(WIFI_STA);
  scanNetworks();                       // scan first, before any phone is connected

  WiFi.mode(WIFI_AP_STA);               // hotspot (AP) + able to connect as a client (STA)
  WiFi.softAP(AP_SSID, AP_PASS);
  delay(500);
  Serial.printf("Hotspot  : %s   password: %s\n", AP_SSID, AP_PASS);
  Serial.print("Open     : http://");
  Serial.println(WiFi.softAPIP());

  dns.setErrorReplyCode(DNSReplyCode::NoError);
  dns.start(53, "*", WiFi.softAPIP());  // every address leads here, so the phone opens the page itself

  web.on("/", HTTP_GET, handleRoot);
  web.on("/rescan", HTTP_GET, handleRescan);
  web.on("/save", HTTP_POST, handleSave);
  web.onNotFound(redirectToPortal);
  web.begin();

  unsigned long started = millis();
  unsigned long lastBlink = 0;
  bool blink = false;
  while (true) {
    dns.processNextRequest();
    web.handleClient();
    if (millis() - lastBlink > 500) {
      lastBlink = millis();
      blink = !blink;
      setLed(LED_RED, blink);
    }
    if (hasConfig && millis() - started > PORTAL_RETRY_MS) {
      Serial.println("Portal timeout - restarting to retry the saved Wi-Fi.");
      ESP.restart();
    }
    yield();
  }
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
  doc["device_id"] = cfg.deviceId;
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
    Serial.println("Could not reach the server. Is it running on 0.0.0.0:8000 and is the backend address right? (type 'setup' to change it)");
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
    Serial.println("Backend rejected this terminal's key. Pair it again: create a new code on the website, then type 'setup'.");
    flash(LED_RED, 1000);
  } else {
    Serial.printf("HTTP %d, status=%s\n", code, status);
    flash(LED_RED, 1000);
  }
}

// ---------------- Payment ----------------
void payWithCard(const String &uid, long amount) {
  // One reference per payment ATTEMPT. Retries below reuse it, so the backend can never charge twice.
  String reference = cfg.deviceId + "-" + String(ESP.getChipId(), HEX) + "-" + String(nextCounter());

  JsonDocument doc;
  doc["device_id"] = cfg.deviceId;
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
    Serial.printf("Backend rejected this terminal (%s). Check the Devices page; re-pair if needed.\n", status);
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

  if (line.equalsIgnoreCase("setup")) {
    startPortal();                       // never returns (restarts after saving)
    return;
  }
  if (line.equalsIgnoreCase("status")) {
    printStatus();
    return;
  }
  if (line.equalsIgnoreCase("c") || line == "0") {
    pendingAmount = 0;
    Serial.println("Cancelled. Next tap = registration scan.");
    return;
  }

  for (unsigned int i = 0; i < line.length(); i++) {
    if (!isDigit(line[i])) {
      Serial.println("Type a whole number for the fare (e.g. 100), 'c' to cancel, 'setup' or 'status'.");
      return;
    }
  }

  long amount = line.toInt();
  if (amount <= 0 || amount > MAX_AMOUNT) {
    Serial.printf("Amount must be between 1 and %ld.\n", MAX_AMOUNT);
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
        String line = lineBuf;
        lineBuf = "";
        processLine(line);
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
  Serial.println("=== SmartKeke Terminal (test v0.3) ===");

  pinMode(LED_GREEN, OUTPUT);
  pinMode(LED_RED, OUTPUT);
  setLed(LED_GREEN, false);
  setLed(LED_RED, false);

  EEPROM.begin(512);
  SPI.begin();
  rfid.PCD_Init();
  Serial.print("RC522 firmware version: 0x");
  Serial.println(rfid.PCD_ReadRegister(MFRC522::VersionReg), HEX);

  hasConfig = loadConfig();
  if (!hasConfig) {
    Serial.println("No saved settings yet -> starting setup portal.");
    startPortal();
  }

  if (!connectWiFi()) {
    Serial.println("Opening the setup portal so you can fix the Wi-Fi details.");
    startPortal();
  }

  if (!activateDevice()) {
    Serial.println("This terminal is not paired yet. Opening the setup portal.");
    startPortal();
  }

  printStatus();
  Serial.println();
  Serial.println("Type an amount + Enter, then tap a card to PAY.");
  Serial.println("Tap a card with no amount typed to REGISTER it (after clicking Register student).");
  Serial.println("Commands: c = cancel | setup = Wi-Fi/backend/pairing | status");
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

  if (!isPaired()) {
    Serial.println("Terminal is not paired. Type 'setup'.");
    flash(LED_RED, 1000);
    return;
  }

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
