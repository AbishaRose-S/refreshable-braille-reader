"""
main.py
-------
CLI orchestrator — ties the entire pipeline together.

Modes
─────
  image    Process a single image file and send to ESP32
  text     Convert raw text and send to ESP32
  live     Continuous ADB screen capture → OCR → Braille → ESP32
  preview  Convert text and print Braille without sending to ESP32

Usage examples
──────────────
  python main.py image screenshot.png
  python main.py image screenshot.png --engine ai

  python main.py text "Hello from Python"

  python main.py live --fps 1.5 --engine ai
  python main.py live --fps 2 --engine tesseract --no-send

  python main.py preview "Hackathon 2026"

Environment variables (all optional)
─────────────────────────────────────
  ESP32_IP          http://192.168.1.100
  ESP32_TRANSPORT   wifi | bluetooth
  ESP32_BT_PORT     COM5
  DISPLAY_LINE_LEN  20
  TESSERACT_CMD     C:\\Program Files\\Tesseract-OCR\\tesseract.exe
"""

import argparse
import logging
import os
import sys
import time
from pathlib import Path

# ── Path setup ─────────────────────────────────────────────────────────────────
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "android_capture"))
sys.path.insert(0, str(ROOT / "models"))

from braille_converter import convert, to_payload
from esp32_sender     import send_braille, ESP32_TRANSPORT, ESP32_IP

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ── Config ─────────────────────────────────────────────────────────────────────
DISPLAY_LINE_LEN = int(os.environ.get("DISPLAY_LINE_LEN", "20"))


# ── Helper: pick OCR engine ────────────────────────────────────────────────────

def _extract_text(source, engine: str) -> tuple[str, float]:
    """
    Extract text from `source` using the requested engine.

    Args:
        source: File path string, PIL Image, or numpy array.
        engine: "tesseract" | "ai" | "auto"

    Returns:
        (text, confidence)
    """
    if engine in ("ai", "auto"):
        try:
            from ai_screen_parser import AIScreenParser
            parser  = AIScreenParser(engine="auto" if engine == "auto" else "auto")
            result  = parser.parse(source)
            return result.text, result.mean_confidence
        except Exception as exc:
            log.warning("AI parser failed (%s) — falling back to tesseract.", exc)

    # Tesseract (default / fallback)
    from ocr_pipeline import extract_text
    return extract_text(source)


# ── Shared pipeline ────────────────────────────────────────────────────────────

def _run_pipeline(
    text: str,
    send: bool = True,
    grade: int = 1,
) -> dict:
    """
    Convert text → Braille, optionally send to ESP32, return result dict.
    """
    result  = convert(text, line_length=DISPLAY_LINE_LEN, grade=grade)
    payload = result.to_esp32_payload()

    log.info(
        "Braille: %d cells across %d lines",
        result.cell_count, result.line_count,
    )

    _print_braille(result)

    esp_response = None
    if send:
        try:
            esp_response = send_braille(payload)
            log.info("ESP32 ✅ %s", esp_response)
        except Exception as exc:
            log.warning("ESP32 unreachable: %s", exc)

    return {"braille": payload, "esp32_response": esp_response}


def _print_braille(result) -> None:
    """Pretty-print the Braille result to the terminal."""
    print("\n── Braille Output ────────────────────────────────────")
    for ln in result.lines:
        print(f"  [{ln.index:02d}]  {ln.content}")
    print(f"  Cells: {result.cell_count}  |  Lines: {result.line_count}")
    print("──────────────────────────────────────────────────────\n")


# ── Mode handlers ──────────────────────────────────────────────────────────────

def cmd_image(args) -> None:
    """Process a single image file."""
    path = args.input
    if not Path(path).exists():
        log.error("File not found: %s", path)
        sys.exit(1)

    log.info("Processing image: %s  [engine=%s]", path, args.engine)
    t0 = time.perf_counter()

    text, conf = _extract_text(path, args.engine)
    t_ocr = time.perf_counter() - t0

    if not text.strip():
        log.error("No text extracted. Check image quality and Tesseract path.")
        sys.exit(1)

    log.info("OCR: %.0f ms, confidence %.1f%%", t_ocr * 1000, conf)
    print(f"\n── Extracted Text (conf={conf:.0f}%) ─────────────────")
    print(text)

    _run_pipeline(text, send=not args.no_send, grade=args.grade)


def cmd_text(args) -> None:
    """Convert raw text and send to ESP32."""
    text = " ".join(args.text)
    log.info("Input text: %s", text)
    _run_pipeline(text, send=not args.no_send, grade=args.grade)


def cmd_preview(args) -> None:
    """Convert text and print Braille without sending to ESP32."""
    text   = " ".join(args.text)
    result = convert(text, line_length=DISPLAY_LINE_LEN, grade=args.grade)
    print(f"\nInput  : {text}")
    print(f"Braille: {result.raw_braille}\n")
    _print_braille(result)


def cmd_live(args) -> None:
    """Continuous ADB capture → OCR → Braille → ESP32 loop."""
    try:
        from adb_capture import ADBCapture
    except ImportError:
        log.error("adb_capture not available. Check android_capture/adb_capture.py")
        sys.exit(1)

    cap = ADBCapture(serial=args.serial, diff_threshold=args.diff)

    log.info(
        "Starting live capture  fps=%.1f  engine=%s  send=%s",
        args.fps, args.engine, not args.no_send,
    )
    print("Press Ctrl+C to stop.\n")

    frame_count = 0
    try:
        for frame in cap.stream(fps=args.fps):
            frame_count += 1
            t0 = time.perf_counter()

            log.info("── Frame %d ──────────────────────────────────────", frame_count)
            text, conf = _extract_text(frame, args.engine)

            if not text.strip():
                log.info("No text in frame — skipping.")
                continue

            t_ocr = time.perf_counter() - t0
            log.info("OCR: %.0f ms, confidence %.1f%%", t_ocr * 1000, conf)
            print(f"\n[Frame {frame_count}] {text[:120]}{'…' if len(text)>120 else ''}")

            t1 = time.perf_counter()
            _run_pipeline(text, send=not args.no_send, grade=args.grade)
            t_total = time.perf_counter() - t0

            log.info(
                "Total latency: %.0f ms  (OCR %.0f ms + Braille + Send)",
                t_total * 1000, t_ocr * 1000,
            )

    except KeyboardInterrupt:
        log.info("Live mode stopped after %d frames.", frame_count)


# ── Argument parser ────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Braille Accessibility System — Screenshot → Braille → ESP32",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # Shared flags
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--no-send", action="store_true",
                        help="Convert to Braille but do NOT send to ESP32")
    shared.add_argument("--grade", type=int, choices=[1, 2], default=1,
                        help="Braille grade (1=uncontracted, 2=contracted)")
    shared.add_argument("--engine", choices=["tesseract", "ai", "auto"],
                        default="auto",
                        help="OCR engine to use")

    sub = parser.add_subparsers(dest="command", required=True)

    # image
    p_img = sub.add_parser("image", parents=[shared],
                           help="Process a single image file")
    p_img.add_argument("input", help="Path to the screenshot / image file")
    p_img.set_defaults(func=cmd_image)

    # text
    p_txt = sub.add_parser("text", parents=[shared],
                           help="Send raw text to ESP32")
    p_txt.add_argument("text", nargs="+", help="Text to convert")
    p_txt.set_defaults(func=cmd_text)

    # preview
    p_pre = sub.add_parser("preview", parents=[shared],
                           help="Preview Braille without sending to ESP32")
    p_pre.add_argument("text", nargs="+", help="Text to preview")
    p_pre.set_defaults(func=cmd_preview)

    # live
    p_live = sub.add_parser("live", parents=[shared],
                            help="Continuous ADB live capture loop")
    p_live.add_argument("--fps",    type=float, default=1.0,
                        help="Captures per second (default 1.0)")
    p_live.add_argument("--serial", default=None,
                        help="ADB device serial (for multiple devices)")
    p_live.add_argument("--diff",   type=float, default=0.015,
                        help="Pixel-diff threshold for new-frame detection")
    p_live.set_defaults(func=cmd_live)

    return parser


# ── Entry point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = build_parser()
    args   = parser.parse_args()

    log.info(
        "Braille System  |  transport=%s  ip=%s  line_len=%d",
        ESP32_TRANSPORT, ESP32_IP, DISPLAY_LINE_LEN,
    )

    args.func(args)
