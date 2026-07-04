# Braille Accessibility System

> **Screenshot → OCR → Braille → ESP32**
> Convert any screen content to refreshable Braille in real time.

---

## Project Structure

```
braily/
├── backend/
│   ├── app.py            ← Flask REST API (entry point)
│   ├── braille.py        ← Grade-1 Braille conversion engine
│   ├── ocr.py            ← OpenCV pre-processing + Tesseract OCR
│   └── esp32_sender.py   ← WiFi / Bluetooth transport to ESP32
│
├── esp32/
│   └── braille_receiver.ino  ← Arduino sketch for ESP32
│
├── templates/
│   └── index.html        ← Web UI (served by Flask)
│
├── static/
│   ├── css/style.css     ← Dark-mode responsive styles
│   └── js/app.js         ← Front-end logic (upload, preview, results)
│
└── requirements.txt
```

---

## 1 — Prerequisites

### Tesseract OCR (required)
Download and install from: https://github.com/tesseract-ocr/tesseract

Default Windows path used by the project:
```
C:\Program Files\Tesseract-OCR\tesseract.exe
```
Override the path with the environment variable:
```
set TESSERACT_CMD=C:\your\path\tesseract.exe
```

### Python ≥ 3.10

---

## 2 — Python Setup

```bash
cd braily
pip install -r requirements.txt
```

---

## 3 — Configure ESP32 connection

Set environment variables before running the server (or edit defaults in `esp32_sender.py`):

| Variable | Default | Description |
|---|---|---|
| `ESP32_IP` | `http://192.168.1.100` | ESP32 WiFi address |
| `ESP32_TRANSPORT` | `wifi` | `wifi` or `bluetooth` |
| `ESP32_BT_PORT` | `COM5` | Bluetooth serial port |
| `DISPLAY_LINE_LEN` | `20` | Braille cells per display row |

**Windows example:**
```powershell
$env:ESP32_IP = "http://192.168.4.1"
$env:DISPLAY_LINE_LEN = "16"
```

---

## 4 — Run the Flask server

```bash
cd braily/backend
python app.py
```

Open your browser at **http://localhost:5000**

---

## 5 — Flash the ESP32

1. Open `esp32/braille_receiver.ino` in **Arduino IDE 2.x**
2. Install board: `esp32` by Espressif (Board Manager)
3. Install library: `ArduinoJson` by Benoit Blanchon (Library Manager)
4. Edit `WIFI_SSID` and `WIFI_PASSWORD` in the sketch
5. Select your board (**ESP32 Dev Module**) and COM port
6. Upload — open Serial Monitor at **115200 baud**
7. Note the IP address printed on first boot
8. Set `ESP32_IP` in your Python environment to that address

---

## 6 — API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Web UI |
| `POST` | `/api/upload` | Image upload → OCR → Braille → ESP32 |
| `POST` | `/api/text` | Raw text → Braille → ESP32 |
| `GET` | `/api/preview?text=...` | Live Braille preview (no ESP32 call) |
| `GET` | `/api/status` | Server + ESP32 config info |

### POST /api/upload
- **Content-Type:** `multipart/form-data`
- **Field:** `image` (PNG / JPG / BMP / TIFF / WebP, max 10 MB)

### POST /api/text
```json
{ "text": "Hello World" }
```

### Response shape (both endpoints)
```json
{
  "success": true,
  "extracted_text": "Hello World",
  "braille": {
    "raw": "⠠⠓⠑⠇⠇⠕ ⠠⠺⠕⠗⠇⠙",
    "lines": ["⠠⠓⠑⠇⠇⠕ ⠠⠺⠕⠗⠇⠙"],
    "line_count": 1
  },
  "esp32_response": { "status": "ok", "cells_received": 12 },
  "esp32_error": null
}
```

---

## 7 — Full Pipeline

```
User uploads screenshot
        │
        ▼
Flask /api/upload (app.py)
        │
        ▼
OpenCV pre-processing (ocr.py)
  • Greyscale → Upscale → Adaptive threshold → Denoise → Deskew
        │
        ▼
Tesseract OCR  →  plain text
        │
        ▼
Grade-1 Braille conversion (braille.py)
  • Letters + Capital prefix
  • Digits + Number indicator
  • Punctuation mapping
  • Line wrapping for display
        │
        ▼
HTTP POST / Serial BT  (esp32_sender.py)
        │
        ▼
ESP32  (braille_receiver.ino)
  • Parses JSON
  • Decodes Braille Unicode → 6-bit dot mask
  • Drives solenoid / piezo pins per cell
        │
        ▼
Refreshable Braille Display
```

---

## 8 — Hardware Wiring (single-cell demo)

| Dot | GPIO |
|-----|------|
| 1 | 13 |
| 2 | 12 |
| 3 | 14 |
| 4 | 27 |
| 5 | 26 |
| 6 | 25 |

For a multi-cell display, chain **74HC595** shift registers (1 per cell) and replace `setCell()` in the sketch with SPI shift-out logic.

---

## 9 — Live Android Capture (ADB)

```bash
# Enable USB debugging on the phone, plug in via USB, then:
adb devices                          # verify device shows "device"

# Single shot
python android_capture/adb_capture.py --once --output screen.png

# Live loop (captures every 0.5 s, skips unchanged frames)
python android_capture/adb_capture.py --fps 2

# Full live pipeline with AI OCR + ESP32
cd backend
python main.py live --fps 1.5 --engine ai
```

---

## 10 — OCR Accuracy Breakdown

| Engine | Accuracy | Speed | GPU? |
|---|---|---|---|
| Tesseract (basic) | ~70–80% | Fast | No |
| Tesseract + preprocessing | ~90–93% | Fast | No |
| EasyOCR | ~95–97% | Medium | Optional |
| PaddleOCR | ~94–96% | Fast | Optional |
| AI (EasyOCR + UI classifier) | ~97–99% | Medium | Optional |

Preprocessing chain that gets you to 90–95% with Tesseract:
```
Greyscale → Upscale → Invert dark-mode → Gaussian blur (5×5)
          → Adaptive threshold → Morphological close → Deskew
```

---

## 11 — CLI Reference (`backend/main.py`)

```bash
# Single image
python main.py image screenshot.png
python main.py image screenshot.png --engine ai --grade 2

# Raw text
python main.py text "Hello World"

# Braille preview (no ESP32)
python main.py preview "The quick brown fox" --no-send

# Live ADB loop
python main.py live --fps 1.5 --engine ai
python main.py live --fps 2 --engine tesseract --no-send
```

---

## 12 — System Latency (optimised)

| Step | Time |
|---|---|
| ADB screenshot capture | ~200 ms |
| OpenCV preprocessing | ~30 ms |
| Tesseract OCR (PSM voting) | ~350 ms |
| EasyOCR (GPU) | ~120 ms |
| Braille conversion | ~5 ms |
| ESP32 WiFi transmission | ~50 ms |
| **Total (Tesseract)** | **~635 ms** |
| **Total (EasyOCR GPU)** | **~405 ms** |

---

## 13 — Hardware Wiring (single-cell demo)

| Dot | GPIO | Position |
|-----|------|----------|
| 1 | 13 | top-left |
| 2 | 12 | mid-left |
| 3 | 14 | bot-left |
| 4 | 27 | top-right |
| 5 | 26 | mid-right |
| 6 | 25 | bot-right |

Navigation buttons (active-LOW, INPUT_PULLUP):

| Button | GPIO |
|--------|------|
| NEXT line | 34 |
| PREV line | 35 |
| REPEAT | 32 |

For a multi-cell display, chain **74HC595** shift registers (1 per cell) and replace `setCell()` in the sketch with SPI shift-out logic.

---

## 14 — Recommended Upgrades

- **AI screen understanding** — use GPT-4o Vision or Gemini to describe UI elements instead of raw OCR
- **Bluetooth LE** — use `bleak` (Python) + BLE characteristic on ESP32 for wireless
- **Android companion app** — screenshot → compress → POST to this Flask server
- **Grade-2 Braille** — install `pylouis` and pass `--grade 2` to `main.py`
- **YOLO UI detection** — detect and label buttons/menus before reading their text
