"""
esp32_sender.py
---------------
Handles all communication from Python backend → ESP32 device.

Supports two transport modes selectable via the ESP32_TRANSPORT env-var:
  - "wifi"      : HTTP POST to ESP32 web-server  (default)
  - "bluetooth" : Serial over BLE / classic BT via PySerial

Wi-Fi mode:
    Set ESP32_IP to your device's IP, e.g. "http://192.168.1.100"
    The endpoint called is  POST /braille

Bluetooth mode:
    Set ESP32_BT_PORT to the COM port, e.g. "COM5" (Windows)
    or "/dev/rfcomm0" (Linux/Mac).
    Baud rate defaults to 115200 (set via ESP32_BT_BAUD).

Retry logic:
    Both transports retry up to MAX_RETRIES times with exponential
    back-off before raising an exception.
"""

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)

# ── Auto-load config.env from project root ────────────────────────────────────
def _load_config_env() -> None:
    """
    Load key=value pairs from config.env into os.environ.
    Searches upward from this file's location to find config.env.
    """
    search = Path(__file__).parent
    for _ in range(4):   # look up to 4 levels up
        candidate = search / "config.env"
        if candidate.exists():
            with open(candidate, encoding="utf-8") as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    key   = key.strip()
                    value = value.split("#")[0].strip()   # strip inline comments
                    # Only set if not already overridden by real env var
                    os.environ.setdefault(key, value)
            log.debug("Loaded config from %s", candidate)
            return
        search = search.parent
    log.debug("No config.env found — using environment variables / defaults.")

_load_config_env()

# ── Configuration from environment (safe defaults) ────────────────────────────
ESP32_IP        = os.environ.get("ESP32_IP",        "http://192.168.1.100")
ESP32_PORT      = int(os.environ.get("ESP32_PORT",  "80"))
ESP32_TRANSPORT = os.environ.get("ESP32_TRANSPORT", "wifi").lower()  # "wifi" | "bluetooth"
ESP32_BT_PORT   = os.environ.get("ESP32_BT_PORT",   "COM5")
ESP32_BT_BAUD   = int(os.environ.get("ESP32_BT_BAUD", "115200"))

MAX_RETRIES     = int(os.environ.get("ESP32_MAX_RETRIES", "3"))
RETRY_DELAY_SEC = float(os.environ.get("ESP32_RETRY_DELAY", "1.5"))
TIMEOUT_SEC     = float(os.environ.get("ESP32_TIMEOUT",     "5.0"))

ENDPOINT        = "/braille"


# ── Wi-Fi transport ────────────────────────────────────────────────────────────

def _send_wifi(payload: dict) -> dict:
    """
    POST the Braille payload to the ESP32 HTTP endpoint.

    Returns the parsed JSON response from the ESP32, or a synthetic
    {"status": "ok"} if the ESP32 responds with plain text "OK".
    """
    try:
        import requests
    except ImportError as exc:
        raise ImportError(
            "The 'requests' package is required for Wi-Fi transport.\n"
            "Install it with:  pip install requests"
        ) from exc

    url = f"{ESP32_IP.rstrip('/')}{ENDPOINT}"
    last_err: Exception | None = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            log.info("[WiFi] Attempt %d/%d → %s", attempt, MAX_RETRIES, url)
            response = requests.post(
                url,
                json=payload,
                timeout=TIMEOUT_SEC,
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()

            # Parse response body
            try:
                return response.json()
            except ValueError:
                # ESP32 may reply with plain "OK"
                return {"status": response.text.strip()}

        except requests.exceptions.ConnectionError as e:
            log.warning("[WiFi] Connection error: %s", e)
            last_err = e
        except requests.exceptions.Timeout as e:
            log.warning("[WiFi] Timeout: %s", e)
            last_err = e
        except requests.exceptions.HTTPError as e:
            log.error("[WiFi] HTTP error %s: %s", response.status_code, e)
            raise

        if attempt < MAX_RETRIES:
            delay = RETRY_DELAY_SEC * (2 ** (attempt - 1))   # exponential back-off
            log.info("[WiFi] Retrying in %.1f s …", delay)
            time.sleep(delay)

    raise ConnectionError(
        f"Failed to reach ESP32 at {url} after {MAX_RETRIES} attempts. "
        f"Last error: {last_err}"
    )


# ── Bluetooth / Serial transport ───────────────────────────────────────────────

def _send_bluetooth(payload: dict) -> dict:
    """
    Send the Braille payload over a serial (Bluetooth) connection.

    The payload is serialised as a newline-terminated JSON string.
    The ESP32 is expected to echo back "OK\\n" or a JSON response.
    """
    try:
        import serial  # type: ignore
    except ImportError as exc:
        raise ImportError(
            "The 'pyserial' package is required for Bluetooth transport.\n"
            "Install it with:  pip install pyserial"
        ) from exc

    message = json.dumps(payload) + "\n"
    last_err: Exception | None = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            log.info(
                "[BT] Attempt %d/%d → %s @ %d baud",
                attempt, MAX_RETRIES, ESP32_BT_PORT, ESP32_BT_BAUD,
            )
            with serial.Serial(ESP32_BT_PORT, ESP32_BT_BAUD,
                               timeout=TIMEOUT_SEC) as ser:
                ser.write(message.encode("utf-8"))
                ser.flush()

                # Read response line
                raw_reply = ser.readline().decode("utf-8", errors="ignore").strip()
                log.info("[BT] ESP32 replied: %s", raw_reply)

                try:
                    return json.loads(raw_reply)
                except ValueError:
                    return {"status": raw_reply or "ok"}

        except Exception as e:  # noqa: BLE001
            log.warning("[BT] Error on attempt %d: %s", attempt, e)
            last_err = e

        if attempt < MAX_RETRIES:
            delay = RETRY_DELAY_SEC * (2 ** (attempt - 1))
            log.info("[BT] Retrying in %.1f s …", delay)
            time.sleep(delay)

    raise ConnectionError(
        f"Failed to communicate with ESP32 over {ESP32_BT_PORT} "
        f"after {MAX_RETRIES} attempts. Last error: {last_err}"
    )


# ── Public API ─────────────────────────────────────────────────────────────────

def send_braille(braille_payload: dict) -> dict:
    """
    Send a Braille payload dict to the ESP32.

    Expected payload shape (produced by braille.braille_to_display_payload):
    {
        "raw":        "<full braille unicode string>",
        "lines":      ["line1", "line2", ...],
        "line_count": <int>
    }

    Returns the ESP32's response as a dict.
    Raises ConnectionError if all retries are exhausted.
    """
    transport = ESP32_TRANSPORT

    if transport == "wifi":
        return _send_wifi(braille_payload)
    elif transport == "bluetooth":
        return _send_bluetooth(braille_payload)
    else:
        raise ValueError(
            f"Unknown transport '{transport}'. "
            "Set ESP32_TRANSPORT to 'wifi' or 'bluetooth'."
        )


def send_text_as_braille(text: str, line_length: int = 20) -> dict:
    """
    Convenience wrapper: convert text → Braille payload → send to ESP32.

    Args:
        text:        Plain text string to convert and transmit.
        line_length: Display row width in Braille cells.

    Returns:
        ESP32 response dict.
    """
    from braille import braille_to_display_payload
    payload = braille_to_display_payload(text, line_length=line_length)
    log.info(
        "Sending %d Braille cells across %d lines via %s …",
        len(payload["raw"]), payload["line_count"], ESP32_TRANSPORT.upper(),
    )
    return send_braille(payload)


# ── Quick self-test ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    test_text = "Hello ESP32"
    print(f"Sending: '{test_text}'")
    try:
        result = send_text_as_braille(test_text)
        print("ESP32 response:", result)
    except ConnectionError as e:
        print(f"Could not reach ESP32: {e}")
