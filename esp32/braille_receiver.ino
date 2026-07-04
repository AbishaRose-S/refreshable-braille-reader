/*
 * braille_receiver.ino
 * --------------------
 * ESP32 firmware — receives Braille data from the Python backend
 * over WiFi (HTTP POST /braille) and drives a refreshable Braille
 * display via solenoid pins.
 *
 * Libraries required (install via Arduino Library Manager):
 *   • ArduinoJson  ≥ 6.x   (Benoit Blanchon)
 *   • WiFi         (built-in ESP32 board package)
 *   • WebServer    (built-in ESP32 board package)
 *
 * ── Hardware wiring (example 8-cell, 6-dot display) ──────────────────
 *   Each Braille cell has 6 dots.  8 cells × 6 pins = 48 pins total.
 *   A shift-register chain (e.g. 6× 74HC595) is the practical choice.
 *
 *   For direct-GPIO demo (1 cell, 6 dots):
 *     DOT_PINS[0..5] → GPIO 13,12,14,27,26,25
 *
 * ── Protocol ──────────────────────────────────────────────────────────
 *   POST http://<ESP32_IP>/braille
 *   Content-Type: application/json
 *   Body:
 *   {
 *     "raw":        "⠓⠑⠇⠇⠕",
 *     "lines":      ["⠓⠑⠇⠇⠕"],
 *     "line_count": 1
 *   }
 *
 * ── Response ──────────────────────────────────────────────────────────
 *   HTTP 200  {"status":"ok","cells_received":5}
 */

#include <WiFi.h>
#include <WebServer.h>
#include <ArduinoJson.h>

// ── WiFi credentials ──────────────────────────────────────────────────────────
const char* WIFI_SSID     = "YOUR_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";

// ── Display configuration ─────────────────────────────────────────────────────
// Number of physical cells your display has (adjust to your hardware).
#define NUM_CELLS    8
// Dot pins for a SINGLE-CELL demo (expand / replace with shift-register logic).
const uint8_t DOT_PINS[6] = { 13, 12, 14, 27, 26, 25 };
// How long each cell is shown before advancing (ms). 0 = static / all at once.
#define CELL_ADVANCE_MS  800

// ── Web server ────────────────────────────────────────────────────────────────
WebServer server(80);

// ── Globals ───────────────────────────────────────────────────────────────────
String   g_brailleRaw  = "";
String   g_lines[64];       // up to 64 display lines
uint8_t  g_lineCount   = 0;
volatile bool g_newData = false;

// ─────────────────────────────────────────────────────────────────────────────
//  Braille Unicode → 6-bit dot mask
//  Each Braille cell U+2800..U+28FF encodes dots 1-8 in bits 0-7.
//  We use only dots 1-6 (Grade-1).
// ─────────────────────────────────────────────────────────────────────────────
uint8_t brailleCharToDotMask(uint32_t codepoint) {
  if (codepoint < 0x2800 || codepoint > 0x28FF) return 0;
  // Bits 0-5 correspond to dots 1-6 (bit 0 = dot1, …, bit 5 = dot6)
  return (uint8_t)(codepoint - 0x2800) & 0x3F;
}

// Decode a single UTF-8 multi-byte character starting at str[pos].
// Returns the Unicode code-point and advances pos.
uint32_t nextCodepoint(const String& str, int& pos) {
  uint8_t b0 = (uint8_t)str[pos];
  if (b0 < 0x80) { pos++; return b0; }
  if ((b0 & 0xE0) == 0xC0) {
    uint32_t cp = ((b0 & 0x1F) << 6) | ((uint8_t)str[pos+1] & 0x3F);
    pos += 2; return cp;
  }
  if ((b0 & 0xF0) == 0xE0) {
    uint32_t cp = ((b0 & 0x0F) << 12)
                | (((uint8_t)str[pos+1] & 0x3F) << 6)
                |  ((uint8_t)str[pos+2] & 0x3F);
    pos += 3; return cp;
  }
  if ((b0 & 0xF8) == 0xF0) {
    uint32_t cp = ((b0 & 0x07) << 18)
                | (((uint8_t)str[pos+1] & 0x3F) << 12)
                | (((uint8_t)str[pos+2] & 0x3F) << 6)
                |  ((uint8_t)str[pos+3] & 0x3F);
    pos += 4; return cp;
  }
  pos++; return 0xFFFD;  // replacement character
}

// ─────────────────────────────────────────────────────────────────────────────
//  Hardware output helpers
// ─────────────────────────────────────────────────────────────────────────────

// Write a 6-bit dot mask to the 6 DOT_PINS (direct GPIO demo).
void setCell(uint8_t mask) {
  for (uint8_t d = 0; d < 6; d++) {
    digitalWrite(DOT_PINS[d], (mask >> d) & 0x01 ? HIGH : LOW);
  }
}

// Clear all pins (all dots down / retracted).
void clearDisplay() {
  for (uint8_t d = 0; d < 6; d++) {
    digitalWrite(DOT_PINS[d], LOW);
  }
}

// Scroll through each character in `line`, displaying it cell-by-cell.
void displayLine(const String& line) {
  int pos = 0;
  int len = line.length();
  while (pos < len) {
    uint32_t cp   = nextCodepoint(line, pos);
    uint8_t  mask = brailleCharToDotMask(cp);
    setCell(mask);
    Serial.printf("  Cell: U+%04X  mask: 0b%c%c%c%c%c%c\n",
      cp,
      (mask>>5)&1?'1':'0', (mask>>4)&1?'1':'0',
      (mask>>3)&1?'1':'0', (mask>>2)&1?'1':'0',
      (mask>>1)&1?'1':'0', (mask>>0)&1?'1':'0');
    delay(CELL_ADVANCE_MS);
  }
  clearDisplay();
}

// ─────────────────────────────────────────────────────────────────────────────
//  HTTP handler  POST /braille
// ─────────────────────────────────────────────────────────────────────────────
void handleBraillePost() {
  if (!server.hasArg("plain")) {
    server.send(400, "application/json", "{\"error\":\"No body\"}");
    return;
  }

  // Parse JSON ----------------------------------------------------------------
  StaticJsonDocument<4096> doc;
  DeserializationError err = deserializeJson(doc, server.arg("plain"));
  if (err) {
    String msg = "{\"error\":\"JSON parse failed: ";
    msg += err.c_str();
    msg += "\"}";
    server.send(400, "application/json", msg);
    return;
  }

  // Extract fields ------------------------------------------------------------
  g_brailleRaw = doc["raw"].as<String>();
  g_lineCount  = 0;

  JsonArray linesArr = doc["lines"].as<JsonArray>();
  for (JsonVariant v : linesArr) {
    if (g_lineCount >= 64) break;
    g_lines[g_lineCount++] = v.as<String>();
  }

  Serial.println("──────────────────────────────────");
  Serial.println("Received Braille data:");
  Serial.print("  Raw  : "); Serial.println(g_brailleRaw);
  Serial.printf("  Lines: %d\n", g_lineCount);
  for (uint8_t i = 0; i < g_lineCount; i++) {
    Serial.printf("  [%02d] %s\n", i + 1, g_lines[i].c_str());
  }
  Serial.println("──────────────────────────────────");

  g_newData = true;

  // Respond -------------------------------------------------------------------
  String resp = "{\"status\":\"ok\",\"cells_received\":";
  resp += String(g_brailleRaw.length());
  resp += "}";
  server.send(200, "application/json", resp);
}

// Health-check endpoint
void handleRoot() {
  server.send(200, "text/plain", "Braille ESP32 ready");
}

// ─────────────────────────────────────────────────────────────────────────────
//  setup()
// ─────────────────────────────────────────────────────────────────────────────
void setup() {
  Serial.begin(115200);
  delay(500);

  // Init display pins
  for (uint8_t d = 0; d < 6; d++) {
    pinMode(DOT_PINS[d], OUTPUT);
    digitalWrite(DOT_PINS[d], LOW);
  }

  // Connect WiFi
  Serial.printf("\nConnecting to '%s'", WIFI_SSID);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint8_t attempts = 0;
  while (WiFi.status() != WL_CONNECTED && attempts < 20) {
    delay(1000);
    Serial.print(".");
    attempts++;
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.println("\nWiFi connected!");
    Serial.print("IP Address: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("\nWiFi connection failed — check credentials.");
  }

  // Register routes
  server.on("/",        HTTP_GET,  handleRoot);
  server.on("/braille", HTTP_POST, handleBraillePost);
  server.begin();

  Serial.println("HTTP server started on port 80.");
}

// ─────────────────────────────────────────────────────────────────────────────
//  loop()
// ─────────────────────────────────────────────────────────────────────────────
void loop() {
  server.handleClient();   // Handle incoming HTTP requests

  // If new Braille data arrived, display it
  if (g_newData) {
    g_newData = false;
    Serial.println("Displaying Braille lines…");
    for (uint8_t i = 0; i < g_lineCount; i++) {
      Serial.printf("Line %d: %s\n", i + 1, g_lines[i].c_str());
      displayLine(g_lines[i]);
      delay(500);  // pause between lines
    }
    clearDisplay();
    Serial.println("Display cycle complete.");
  }
}
