/*
 * braille_display.ino
 * -------------------
 * Production-ready ESP32 firmware for a refreshable Braille display.
 *
 * Features
 * ────────
 * • WiFi HTTP server (POST /braille) — receives JSON from Python backend
 * • Correct dot-activation from Braille Unicode bitmask (U+2800–U+28FF)
 * • Multi-cell display scrolling (configurable NUM_CELLS)
 * • Navigation buttons: NEXT line, PREV line, REPEAT
 * • Status LED feedback (green = connected, blue = data received)
 * • Serial debug output at 115200 baud
 *
 * Hardware setup (single-cell demo — 6 direct GPIO pins)
 * ───────────────────────────────────────────────────────
 *  Dot layout:   1  4
 *                2  5
 *                3  6
 *
 *  GPIO mapping (adjust to your board):
 *    dot 1 → GPIO 13    dot 4 → GPIO 27
 *    dot 2 → GPIO 12    dot 5 → GPIO 26
 *    dot 3 → GPIO 14    dot 6 → GPIO 25
 *
 * For multi-cell displays, replace setCell() with shift-register
 * (74HC595) SPI write logic — see comment block below.
 *
 * Libraries (install via Arduino Library Manager)
 * ───────────────────────────────────────────────
 *  • ArduinoJson ≥ 6.x  (Benoit Blanchon)
 *  • WiFi        (built-in ESP32 package)
 *  • WebServer   (built-in ESP32 package)
 */

#include <WiFi.h>
#include <WebServer.h>
#include <ArduinoJson.h>

// ── WiFi credentials ──────────────────────────────────────────────────────────
const char* WIFI_SSID     = "YOUR_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";

// ── Display configuration ─────────────────────────────────────────────────────
#define NUM_CELLS        8     // physical cells on your display
#define CELL_HOLD_MS   800     // ms each cell is displayed during scroll
#define MAX_LINES       64     // max Braille lines to buffer

// ── Dot GPIO pins (dots 1–6, index 0–5) ───────────────────────────────────────
const uint8_t DOT_PINS[6] = { 13, 12, 14, 27, 26, 25 };

// ── Navigation button GPIO pins ───────────────────────────────────────────────
#define BTN_NEXT   34    // Next line button (active LOW, use INPUT_PULLUP)
#define BTN_PREV   35    // Previous line button
#define BTN_REPEAT 32    // Repeat current line

// ── Status LEDs ───────────────────────────────────────────────────────────────
#define LED_WIFI   2     // Blue LED — WiFi connected
#define LED_DATA  15     // Green LED — data received / playing

// ── Web server ────────────────────────────────────────────────────────────────
WebServer server(80);

// ── State ─────────────────────────────────────────────────────────────────────
String  g_lines[MAX_LINES];
uint8_t g_lineCount   = 0;
int8_t  g_currentLine = 0;
bool    g_newData     = false;
bool    g_playing     = false;

// ─────────────────────────────────────────────────────────────────────────────
//  UTF-8 decoder — returns a single Unicode code-point and advances `pos`.
// ─────────────────────────────────────────────────────────────────────────────
uint32_t nextCodepoint(const String& s, int& pos) {
  if (pos >= (int)s.length()) return 0;

  uint8_t b = (uint8_t)s[pos];

  if (b < 0x80)  { pos++;    return b; }
  if (b < 0xC0)  { pos++;    return 0xFFFD; }   // continuation byte — skip

  uint32_t cp   = 0;
  uint8_t  more = 0;

  if      (b < 0xE0) { cp = b & 0x1F; more = 1; }
  else if (b < 0xF0) { cp = b & 0x0F; more = 2; }
  else               { cp = b & 0x07; more = 3; }
  pos++;

  for (uint8_t i = 0; i < more && pos < (int)s.length(); i++, pos++) {
    uint8_t nb = (uint8_t)s[pos];
    if ((nb & 0xC0) != 0x80) break;     // malformed — stop
    cp = (cp << 6) | (nb & 0x3F);
  }
  return cp;
}

// ─────────────────────────────────────────────────────────────────────────────
//  Braille Unicode → 6-bit dot mask
//
//  The Braille block U+2800..U+28FF stores dot patterns in bits 0–7:
//    bit 0 = dot 1  (top-left)
//    bit 1 = dot 2  (middle-left)
//    bit 2 = dot 3  (bottom-left)
//    bit 3 = dot 4  (top-right)
//    bit 4 = dot 5  (middle-right)
//    bit 5 = dot 6  (bottom-right)
//    bit 6 = dot 7  (optional, Grade-2 / 8-dot)
//    bit 7 = dot 8  (optional)
//
//  We mask to bits 0-5 for standard 6-dot cells.
// ─────────────────────────────────────────────────────────────────────────────
uint8_t codePointToDotMask(uint32_t cp) {
  if (cp < 0x2800 || cp > 0x28FF) return 0x00;
  return (uint8_t)(cp - 0x2800) & 0x3F;   // keep only dots 1–6
}

// ─────────────────────────────────────────────────────────────────────────────
//  Hardware: raise/lower solenoid pins
// ─────────────────────────────────────────────────────────────────────────────

void setCell(uint8_t mask) {
  for (uint8_t d = 0; d < 6; d++) {
    digitalWrite(DOT_PINS[d], (mask >> d) & 0x01 ? HIGH : LOW);
  }
}

void clearAllDots() {
  for (uint8_t d = 0; d < 6; d++) {
    digitalWrite(DOT_PINS[d], LOW);
  }
}

/*
 * ── Shift-register multi-cell version (uncomment if using 74HC595) ───────────
 * #define SR_DATA  23
 * #define SR_CLOCK 18
 * #define SR_LATCH 5
 *
 * void setMultiCellDisplay(uint8_t* masks, uint8_t count) {
 *   digitalWrite(SR_LATCH, LOW);
 *   for (int c = count - 1; c >= 0; c--)   // MSB first
 *     shiftOut(SR_DATA, SR_CLOCK, MSBFIRST, masks[c]);
 *   digitalWrite(SR_LATCH, HIGH);
 * }
 * ─────────────────────────────────────────────────────────────────────────────
 */

// ─────────────────────────────────────────────────────────────────────────────
//  Display one Braille line — scroll through cells one at a time
// ─────────────────────────────────────────────────────────────────────────────
void displayLine(const String& line) {
  if (line.length() == 0) {
    clearAllDots();
    delay(CELL_HOLD_MS);
    return;
  }

  digitalWrite(LED_DATA, HIGH);

  int pos = 0;
  while (pos < (int)line.length()) {
    uint32_t cp   = nextCodepoint(line, pos);
    uint8_t  mask = codePointToDotMask(cp);

    setCell(mask);

    // Debug
    Serial.printf("  Cell U+%04X  dots:", cp);
    for (int d = 5; d >= 0; d--)
      Serial.print((mask >> d) & 1);
    Serial.println();

    delay(CELL_HOLD_MS);
  }

  clearAllDots();
  digitalWrite(LED_DATA, LOW);
}

// ─────────────────────────────────────────────────────────────────────────────
//  HTTP handler  POST /braille
// ─────────────────────────────────────────────────────────────────────────────
void handleBraillePost() {
  if (!server.hasArg("plain")) {
    server.send(400, "application/json", "{\"error\":\"no body\"}");
    return;
  }

  StaticJsonDocument<8192> doc;
  DeserializationError err = deserializeJson(doc, server.arg("plain"));

  if (err) {
    String msg = String("{\"error\":\"JSON: ") + err.c_str() + "\"}";
    server.send(400, "application/json", msg);
    return;
  }

  // Extract lines array
  g_lineCount   = 0;
  g_currentLine = 0;

  JsonArray arr = doc["lines"].as<JsonArray>();
  for (JsonVariant v : arr) {
    if (g_lineCount >= MAX_LINES) break;
    g_lines[g_lineCount++] = v.as<String>();
  }

  String raw = doc["raw"] | "";

  Serial.println("──────────────────────────────────────────────────");
  Serial.printf("Received: %d lines, %d raw cells\n",
                g_lineCount, (int)raw.length());
  for (uint8_t i = 0; i < g_lineCount; i++)
    Serial.printf("  [%02d] %s\n", i, g_lines[i].c_str());
  Serial.println("──────────────────────────────────────────────────");

  g_newData = true;

  // Acknowledge
  String resp = "{\"status\":\"ok\",\"lines_received\":";
  resp += String(g_lineCount);
  resp += "}";
  server.send(200, "application/json", resp);
}

void handleRoot() {
  String info = "Braille ESP32 ready\nIP: ";
  info += WiFi.localIP().toString();
  server.send(200, "text/plain", info);
}

void handleNotFound() {
  server.send(404, "text/plain", "Not found");
}

// ─────────────────────────────────────────────────────────────────────────────
//  Navigation button handling
// ─────────────────────────────────────────────────────────────────────────────
void checkButtons() {
  static uint32_t lastDebounce = 0;
  if (millis() - lastDebounce < 200) return;

  if (digitalRead(BTN_NEXT) == LOW && g_lineCount > 0) {
    lastDebounce  = millis();
    g_currentLine = (g_currentLine + 1) % g_lineCount;
    Serial.printf("BTN NEXT → line %d\n", g_currentLine);
    displayLine(g_lines[g_currentLine]);
  }
  else if (digitalRead(BTN_PREV) == LOW && g_lineCount > 0) {
    lastDebounce  = millis();
    g_currentLine = (g_currentLine - 1 + g_lineCount) % g_lineCount;
    Serial.printf("BTN PREV → line %d\n", g_currentLine);
    displayLine(g_lines[g_currentLine]);
  }
  else if (digitalRead(BTN_REPEAT) == LOW && g_lineCount > 0) {
    lastDebounce = millis();
    Serial.printf("BTN REPEAT → line %d\n", g_currentLine);
    displayLine(g_lines[g_currentLine]);
  }
}

// ─────────────────────────────────────────────────────────────────────────────
//  setup()
// ─────────────────────────────────────────────────────────────────────────────
void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("\n=== Braille Display ESP32 Booting ===");

  // Dot pins
  for (uint8_t d = 0; d < 6; d++) {
    pinMode(DOT_PINS[d], OUTPUT);
    digitalWrite(DOT_PINS[d], LOW);
  }

  // Button pins (active-LOW with internal pull-up)
  pinMode(BTN_NEXT,   INPUT_PULLUP);
  pinMode(BTN_PREV,   INPUT_PULLUP);
  pinMode(BTN_REPEAT, INPUT_PULLUP);

  // LEDs
  pinMode(LED_WIFI, OUTPUT);
  pinMode(LED_DATA, OUTPUT);

  // Connect WiFi
  Serial.printf("Connecting to '%s'", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  uint8_t tries = 0;
  while (WiFi.status() != WL_CONNECTED && tries < 30) {
    delay(500);
    Serial.print(".");
    tries++;
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.println();
    Serial.print("WiFi connected! IP: ");
    Serial.println(WiFi.localIP());
    digitalWrite(LED_WIFI, HIGH);
  } else {
    Serial.println("\nWiFi FAILED — check credentials.");
  }

  // HTTP routes
  server.on("/",        HTTP_GET,  handleRoot);
  server.on("/braille", HTTP_POST, handleBraillePost);
  server.onNotFound(handleNotFound);
  server.begin();

  Serial.println("HTTP server started. POST /braille to send Braille data.");
  Serial.println("Navigation: GPIO34=NEXT, GPIO35=PREV, GPIO32=REPEAT");
}

// ─────────────────────────────────────────────────────────────────────────────
//  loop()
// ─────────────────────────────────────────────────────────────────────────────
void loop() {
  server.handleClient();
  checkButtons();

  // Auto-play new data: scroll through all lines once
  if (g_newData && g_lineCount > 0) {
    g_newData = false;
    Serial.printf("Auto-playing %d lines…\n", g_lineCount);

    for (uint8_t i = 0; i < g_lineCount; i++) {
      g_currentLine = i;
      Serial.printf("Playing line %d: %s\n", i, g_lines[i].c_str());
      displayLine(g_lines[i]);
      delay(300);   // brief pause between lines

      // Check for button press mid-scroll
      server.handleClient();
      checkButtons();
    }

    clearAllDots();
    Serial.println("Playback complete.");
  }
}
