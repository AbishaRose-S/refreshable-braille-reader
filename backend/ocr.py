"""
ocr.py
------
Image pre-processing + OCR extraction pipeline using OpenCV and Tesseract.

Pre-processing steps applied (in order):
  1. Convert to greyscale
  2. Upscale small images (helps Tesseract on low-res screenshots)
  3. Adaptive thresholding (handles uneven lighting / dark mode UIs)
  4. Denoise / morph-close (removes salt-and-pepper noise)
  5. Optional deskew (straightens slightly rotated scans)

Tesseract is called with --oem 3 --psm 6 for best accuracy on
screen-shot / document-style input.
"""

import os
import re
import logging
from pathlib import Path

import cv2
import numpy as np
import pytesseract
from PIL import Image

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")
log = logging.getLogger(__name__)

# ── Tesseract path (Windows default; override via env var) ────────────────────
_DEFAULT_TESS = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
pytesseract.pytesseract.tesseract_cmd = os.environ.get(
    "TESSERACT_CMD", _DEFAULT_TESS
)


# ── Internal helpers ──────────────────────────────────────────────────────────

def _to_cv2(source) -> np.ndarray:
    """Accept a file path (str/Path), PIL Image, or numpy array."""
    if isinstance(source, (str, Path)):
        img = cv2.imread(str(source))
        if img is None:
            raise FileNotFoundError(f"Cannot read image: {source}")
        return img
    if isinstance(source, Image.Image):
        return cv2.cvtColor(np.array(source), cv2.COLOR_RGB2BGR)
    if isinstance(source, np.ndarray):
        return source.copy()
    raise TypeError(f"Unsupported image type: {type(source)}")


def _deskew(gray: np.ndarray) -> np.ndarray:
    """Correct small rotation angles (≤ ±15°) using minAreaRect."""
    coords = np.column_stack(np.where(gray < 128))
    if coords.shape[0] < 5:
        return gray
    angle = cv2.minAreaRect(coords)[-1]
    if angle < -45:
        angle = 90 + angle
    if abs(angle) < 0.5:          # negligible — skip
        return gray
    h, w = gray.shape
    center = (w // 2, h // 2)
    M = cv2.getRotationMatrix2D(center, angle, 1.0)
    rotated = cv2.warpAffine(
        gray, M, (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return rotated


# ── Public API ────────────────────────────────────────────────────────────────

def preprocess_image(source, deskew: bool = True, invert_dark: bool = True) -> np.ndarray:
    """
    Return a cleaned greyscale numpy array ready for Tesseract.

    Preprocessing chain:
      1. Greyscale
      2. Upscale (< 720 px wide → 2×)
      3. Dark-mode auto-inversion  (white-on-dark screenshots)
      4. Gaussian blur 5×5         (removes JPEG/PNG compression noise)
      5. Adaptive threshold        (handles uneven lighting)
      6. Morphological close       (fills pin-holes in letter strokes)
      7. Deskew                    (corrects rotation ≤ ±15°)

    Args:
        source:      File path, PIL Image, or numpy array.
        deskew:      Whether to attempt deskew correction.
        invert_dark: Auto-invert dark-mode (white-on-dark) screenshots.
    """
    img = _to_cv2(source)

    # 1. Greyscale
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    # 2. Upscale if image is small (< 720 px wide)
    h, w = gray.shape
    if w < 720:
        scale = 720 / w
        gray = cv2.resize(gray, None, fx=scale, fy=scale,
                          interpolation=cv2.INTER_CUBIC)
        log.debug("Upscaled image by %.1fx", scale)

    # 3. Dark-mode auto-inversion
    #    If the mean pixel value is below 110 the background is dark —
    #    invert so text is always dark-on-white before thresholding.
    if invert_dark and float(np.mean(gray)) < 110.0:
        gray = cv2.bitwise_not(gray)
        log.debug("Dark-mode detected — image inverted.")

    # 4. Gaussian blur (5×5)
    #    Smooths JPEG/PNG compression artefacts and UI icon edges
    #    that confuse Tesseract glyph recognition.
    blur = cv2.GaussianBlur(gray, (5, 5), 0)

    # 5. Adaptive threshold
    binary = cv2.adaptiveThreshold(
        blur, 255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY, 11, 2,
    )

    # 4. Denoise with morphological closing (fills small dark gaps in letters)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))
    cleaned = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)

    # 5. Optional deskew
    if deskew:
        cleaned = _deskew(cleaned)

    return cleaned


def extract_text(
    source,
    lang: str = "eng",
    deskew: bool = True,
    clean_whitespace: bool = True,
) -> str:
    """
    Full OCR pipeline: preprocess → Tesseract → cleaned text string.

    Args:
        source:            File path, PIL Image, or numpy array.
        lang:              Tesseract language code (default "eng").
        deskew:            Whether to apply deskew correction.
        clean_whitespace:  Strip excessive blank lines / leading spaces.

    Returns:
        Extracted plain-text string.
    """
    processed = preprocess_image(source, deskew=deskew)

    # Build Tesseract config
    custom_config = r"--oem 3 --psm 6"

    pil_img = Image.fromarray(processed)
    raw_text: str = pytesseract.image_to_string(
        pil_img, lang=lang, config=custom_config
    )

    log.info("OCR extracted %d characters.", len(raw_text))

    if clean_whitespace:
        # Collapse runs of blank lines to a single blank line
        raw_text = re.sub(r"\n{3,}", "\n\n", raw_text)
        # Strip trailing whitespace on each line
        lines = [ln.rstrip() for ln in raw_text.splitlines()]
        raw_text = "\n".join(lines).strip()

    return raw_text


def extract_text_from_bytes(
    image_bytes: bytes,
    lang: str = "eng",
    deskew: bool = True,
) -> str:
    """
    Convenience wrapper for Flask file uploads (bytes → text).

    Args:
        image_bytes: Raw bytes of the uploaded image file.
        lang:        Tesseract language code.
        deskew:      Whether to apply deskew correction.
    """
    import io
    pil_img = Image.open(io.BytesIO(image_bytes))
    return extract_text(pil_img, lang=lang, deskew=deskew)


# ── Quick self-test ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    path = sys.argv[1] if len(sys.argv) > 1 else "screenshot.png"
    print(f"Processing: {path}")
    text = extract_text(path)
    print("── Extracted Text ──────────────────────")
    print(text)
    print("────────────────────────────────────────")
