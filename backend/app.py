"""
app.py
------
Flask REST API — the central hub of the Braille pipeline.

Endpoints
─────────
GET  /              → Serve the web UI (templates/index.html)
POST /api/upload    → Upload image → OCR → Braille → ESP32
POST /api/text      → Send raw text directly → Braille → ESP32
GET  /api/status    → Returns ESP32 config + server health info
GET  /api/preview   → Return Braille preview for text (no ESP32 call)

Run
───
  python app.py                   # development server
  flask run --host=0.0.0.0        # same thing via flask CLI

Environment variables (all optional):
  FLASK_SECRET_KEY   - Flask secret (default: dev key)
  ESP32_IP           - ESP32 WiFi address  (default: http://192.168.1.100)
  ESP32_TRANSPORT    - "wifi" | "bluetooth"  (default: wifi)
  ESP32_BT_PORT      - Bluetooth COM port  (default: COM5)
  TESSERACT_CMD      - Path to tesseract.exe
  DISPLAY_LINE_LEN   - Braille cells per display row  (default: 20)
"""

import logging
import os
import sys
from pathlib import Path

from flask import Flask, jsonify, render_template, request

# Add the backend directory to sys.path so sibling imports work whether
# we run from repo root or from inside backend/
sys.path.insert(0, str(Path(__file__).parent))

# Load config.env before any other local imports so env vars are ready
from esp32_sender import _load_config_env as _load_cfg  # noqa: E402
_load_cfg()

from braille import braille_to_display_payload
from esp32_sender import (
    ESP32_IP, ESP32_TRANSPORT, ESP32_BT_PORT,
    send_braille,
)
from ocr import extract_text_from_bytes

# ── App setup ─────────────────────────────────────────────────────────────────

app = Flask(
    __name__,
    template_folder=str(Path(__file__).parent.parent / "templates"),
    static_folder=str(Path(__file__).parent.parent / "static"),
)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "braille-dev-secret-2026")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

DISPLAY_LINE_LEN  = int(os.environ.get("DISPLAY_LINE_LEN", "20"))
ALLOWED_MIMETYPES = {"image/png", "image/jpeg", "image/bmp",
                     "image/tiff", "image/webp"}
MAX_UPLOAD_MB     = 10


# ── Route helpers ──────────────────────────────────────────────────────────────

def _error(message: str, code: int = 400) -> tuple:
    log.warning("API error %d: %s", code, message)
    return jsonify({"success": False, "error": message}), code


def _success(data: dict) -> tuple:
    return jsonify({"success": True, **data}), 200


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    """Serve the main web UI."""
    return render_template("index.html")


# ─── POST /api/upload ──────────────────────────────────────────────────────────
@app.route("/api/upload", methods=["POST"])
def api_upload():
    """
    Accepts a multipart file upload (field name: 'image').

    Pipeline:  image bytes → OCR → Braille conversion → send to ESP32

    Returns JSON:
    {
      "success": true,
      "extracted_text": "...",
      "braille": { "raw": "...", "lines": [...], "line_count": N },
      "esp32_response": { ... }
    }
    """
    # ── Validate file ──────────────────────────────────────────────────────────
    if "image" not in request.files:
        return _error("No file part named 'image' in the request.")

    file = request.files["image"]

    if file.filename == "":
        return _error("No file selected.")

    content_type = file.content_type or ""
    if content_type not in ALLOWED_MIMETYPES:
        return _error(
            f"Unsupported file type '{content_type}'. "
            f"Allowed: {', '.join(sorted(ALLOWED_MIMETYPES))}"
        )

    image_bytes = file.read()
    if len(image_bytes) > MAX_UPLOAD_MB * 1024 * 1024:
        return _error(f"File too large (max {MAX_UPLOAD_MB} MB).")

    # ── OCR ────────────────────────────────────────────────────────────────────
    try:
        log.info("Running OCR on uploaded image (%d bytes) …", len(image_bytes))
        text = extract_text_from_bytes(image_bytes)
    except Exception as exc:
        log.exception("OCR failed")
        return _error(f"OCR processing failed: {exc}", code=500)

    if not text.strip():
        return _error("No text could be extracted from the image.", code=422)

    # ── Braille conversion ─────────────────────────────────────────────────────
    payload = braille_to_display_payload(text, line_length=DISPLAY_LINE_LEN)
    log.info(
        "Braille: %d cells, %d lines", len(payload["raw"]), payload["line_count"]
    )

    # ── Send to ESP32 ──────────────────────────────────────────────────────────
    esp_response: dict | None = None
    esp_error: str | None = None
    try:
        esp_response = send_braille(payload)
        log.info("ESP32 response: %s", esp_response)
    except Exception as exc:
        log.warning("ESP32 send failed (non-fatal): %s", exc)
        esp_error = str(exc)

    return _success({
        "extracted_text": text,
        "braille": payload,
        "esp32_response": esp_response,
        "esp32_error": esp_error,
    })


# ─── POST /api/text ────────────────────────────────────────────────────────────
@app.route("/api/text", methods=["POST"])
def api_text():
    """
    Send raw text directly through the Braille pipeline.

    Request JSON: { "text": "Hello World" }

    Returns same shape as /api/upload (without extracted_text field).
    """
    data = request.get_json(silent=True) or {}
    text: str = data.get("text", "").strip()

    if not text:
        return _error("'text' field is required and must not be empty.")

    payload = braille_to_display_payload(text, line_length=DISPLAY_LINE_LEN)

    esp_response = None
    esp_error    = None
    try:
        esp_response = send_braille(payload)
    except Exception as exc:
        log.warning("ESP32 send failed (non-fatal): %s", exc)
        esp_error = str(exc)

    return _success({
        "input_text": text,
        "braille": payload,
        "esp32_response": esp_response,
        "esp32_error": esp_error,
    })


# ─── GET /api/preview ─────────────────────────────────────────────────────────
@app.route("/api/preview", methods=["GET"])
def api_preview():
    """
    Convert ?text=... to Braille and return the result — no ESP32 call.
    Useful for live preview in the UI.
    """
    text = request.args.get("text", "").strip()
    if not text:
        return _error("'text' query parameter is required.")

    payload = braille_to_display_payload(text, line_length=DISPLAY_LINE_LEN)
    return _success({"braille": payload})


# ─── GET /api/status ──────────────────────────────────────────────────────────
@app.route("/api/status", methods=["GET"])
def api_status():
    """Return current configuration and health status."""
    from esp32_sender import ESP32_IP as _ip, ESP32_TRANSPORT as _tr, ESP32_BT_PORT as _bt
    is_placeholder = _ip in ("http://192.168.1.100", "192.168.1.100")
    return _success({
        "server": "running",
        "display_line_length": DISPLAY_LINE_LEN,
        "esp32": {
            "transport":      _tr,
            "ip":             _ip if _tr == "wifi" else None,
            "bt_port":        _bt if _tr == "bluetooth" else None,
            "configured":     not is_placeholder,
            "hint":           (
                "ESP32 IP is still the default placeholder. "
                "Edit config.env → set ESP32_IP to your device's IP, then restart."
            ) if is_placeholder else None,
        },
    })


# ── Dev entry-point ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    port = int(os.environ.get("FLASK_PORT", 5000))
    log.info("Starting Braille Backend on http://0.0.0.0:%d", port)
    app.run(host="0.0.0.0", port=port, debug=True)
