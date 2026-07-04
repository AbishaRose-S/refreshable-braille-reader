"""
ai_screen_parser.py
-------------------
AI-powered screen understanding: goes beyond raw OCR to detect
UI components, read structured content, and rank text regions
by accessibility priority.

Engine priority (auto-selected based on installed packages):
  1. EasyOCR  — GPU-accelerated, 97–99% accuracy on clean text
  2. PaddleOCR — CPU-friendly, strong on mixed-language content
  3. Tesseract — Fallback (always available)

Outputs
───────
• Detected text regions with bounding boxes and confidence scores
• UI element type guesses (button, label, nav-bar, notification…)
• Priority-ranked text list for Braille reading order
• Final merged plain-text string

Usage
─────
  from models.ai_screen_parser import AIScreenParser

  parser = AIScreenParser()             # auto-selects best engine
  result = parser.parse("screenshot.png")

  print(result.text)                    # clean merged text
  for region in result.regions:
      print(region.type, region.text, region.confidence)
"""

import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

# ── Data classes ───────────────────────────────────────────────────────────────

@dataclass
class TextRegion:
    """A detected text region on the screen."""
    text:       str
    confidence: float          # 0–100
    bbox:       tuple          # (x, y, w, h) in pixels
    type:       str = "text"   # "button" | "label" | "nav" | "notification" | "text"
    priority:   int = 99       # lower = higher priority in Braille reading order


@dataclass
class ParseResult:
    """Full AI parsing output."""
    text:    str                           # merged plain text
    regions: list[TextRegion] = field(default_factory=list)
    engine:  str = "unknown"
    mean_confidence: float = 0.0


# ── UI region classifier ───────────────────────────────────────────────────────

# Heuristic keyword → UI element type → Braille priority
_UI_HINTS: list[tuple[list[str], str, int]] = [
    (["notification", "alert", "warning", "error"],       "notification",  1),
    (["ok", "yes", "no", "cancel", "confirm", "submit",
      "send", "next", "back", "close", "done"],           "button",        2),
    (["menu", "settings", "home", "search", "profile"],   "nav",           3),
    (["reply", "forward", "like", "share", "comment"],    "action",        4),
]


def _classify_region(text: str) -> tuple[str, int]:
    """Return (ui_type, priority) based on keyword heuristics."""
    lower = text.lower().strip()
    for keywords, ui_type, priority in _UI_HINTS:
        if any(kw in lower for kw in keywords):
            return ui_type, priority
    return "text", 99


# ── EasyOCR engine ─────────────────────────────────────────────────────────────

class _EasyOCREngine:
    NAME = "easyocr"

    def __init__(self, lang: list[str] = None, use_gpu: bool = False):
        try:
            import easyocr  # type: ignore
        except ImportError:
            raise ImportError(
                "EasyOCR not installed. Run:  pip install easyocr"
            )
        self._lang    = lang or ["en"]
        self._use_gpu = use_gpu
        log.info("Loading EasyOCR model (GPU=%s) …", use_gpu)
        self._reader = easyocr.Reader(self._lang, gpu=use_gpu, verbose=False)
        log.info("EasyOCR ready.")

    def parse(self, image: np.ndarray) -> list[TextRegion]:
        """Run EasyOCR and return list of TextRegion."""
        results = self._reader.readtext(image, detail=1)
        regions: list[TextRegion] = []
        for (bbox_pts, text, conf) in results:
            if not text.strip():
                continue
            xs = [p[0] for p in bbox_pts]
            ys = [p[1] for p in bbox_pts]
            bbox = (int(min(xs)), int(min(ys)),
                    int(max(xs) - min(xs)), int(max(ys) - min(ys)))
            ui_type, priority = _classify_region(text)
            regions.append(TextRegion(
                text=text.strip(),
                confidence=float(conf) * 100,
                bbox=bbox,
                type=ui_type,
                priority=priority,
            ))
        return regions


# ── PaddleOCR engine ───────────────────────────────────────────────────────────

class _PaddleOCREngine:
    NAME = "paddleocr"

    def __init__(self, lang: str = "en", use_gpu: bool = False):
        try:
            from paddleocr import PaddleOCR  # type: ignore
        except ImportError:
            raise ImportError(
                "PaddleOCR not installed. Run:  pip install paddlepaddle paddleocr"
            )
        log.info("Loading PaddleOCR model …")
        self._ocr = PaddleOCR(use_angle_cls=True, lang=lang, use_gpu=use_gpu, show_log=False)
        log.info("PaddleOCR ready.")

    def parse(self, image: np.ndarray) -> list[TextRegion]:
        results = self._ocr.ocr(image, cls=True)
        regions: list[TextRegion] = []
        if not results or not results[0]:
            return regions
        for line in results[0]:
            bbox_pts, (text, conf) = line
            if not text.strip():
                continue
            xs = [p[0] for p in bbox_pts]
            ys = [p[1] for p in bbox_pts]
            bbox = (int(min(xs)), int(min(ys)),
                    int(max(xs) - min(xs)), int(max(ys) - min(ys)))
            ui_type, priority = _classify_region(text)
            regions.append(TextRegion(
                text=text.strip(),
                confidence=float(conf) * 100,
                bbox=bbox,
                type=ui_type,
                priority=priority,
            ))
        return regions


# ── Tesseract fallback engine ──────────────────────────────────────────────────

class _TesseractEngine:
    NAME = "tesseract"

    def parse(self, image: np.ndarray) -> list[TextRegion]:
        import pytesseract
        pil = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        data = pytesseract.image_to_data(
            pil,
            config="--oem 3 --psm 11",
            output_type=pytesseract.Output.DICT,
        )
        regions: list[TextRegion] = []
        n = len(data["text"])
        for i in range(n):
            text = data["text"][i].strip()
            conf = data["conf"][i]
            if not text or not isinstance(conf, (int, float)) or conf < 0:
                continue
            bbox = (data["left"][i], data["top"][i],
                    data["width"][i], data["height"][i])
            ui_type, priority = _classify_region(text)
            regions.append(TextRegion(
                text=text,
                confidence=float(conf),
                bbox=bbox,
                type=ui_type,
                priority=priority,
            ))
        return regions


# ── AIScreenParser (public class) ──────────────────────────────────────────────

class AIScreenParser:
    """
    Auto-selects the best available OCR engine and parses a screenshot
    into structured, priority-ranked text regions.
    """

    def __init__(
        self,
        engine:  str  = "auto",   # "easyocr" | "paddleocr" | "tesseract" | "auto"
        use_gpu: bool = False,
        lang           = None,     # list for EasyOCR, str for PaddleOCR
        min_confidence: float = 40.0,
    ):
        self._min_conf  = min_confidence
        self._engine    = self._load_engine(engine, use_gpu, lang)

    def _load_engine(self, engine_name: str, use_gpu: bool, lang):
        if engine_name == "easyocr":
            return _EasyOCREngine(lang=lang or ["en"], use_gpu=use_gpu)
        if engine_name == "paddleocr":
            return _PaddleOCREngine(lang=lang or "en", use_gpu=use_gpu)
        if engine_name == "tesseract":
            return _TesseractEngine()

        # Auto — try in order of accuracy
        for cls, kwargs in [
            (_EasyOCREngine,   {"lang": lang or ["en"], "use_gpu": use_gpu}),
            (_PaddleOCREngine, {"lang": lang or "en",   "use_gpu": use_gpu}),
            (_TesseractEngine, {}),
        ]:
            try:
                engine = cls(**kwargs)
                log.info("Auto-selected engine: %s", cls.NAME)
                return engine
            except (ImportError, Exception) as e:
                log.debug("%s unavailable: %s", cls.__name__, e)

        raise RuntimeError("No OCR engine available. Install easyocr or pytesseract.")

    @property
    def engine_name(self) -> str:
        return getattr(self._engine, "NAME", "unknown")

    # ── Source → numpy BGR ────────────────────────────────────────────────────

    @staticmethod
    def _load_image(source) -> np.ndarray:
        if isinstance(source, (str, Path)):
            img = cv2.imread(str(source))
            if img is None:
                raise FileNotFoundError(f"Cannot open: {source}")
            return img
        if isinstance(source, Image.Image):
            return cv2.cvtColor(np.array(source.convert("RGB")), cv2.COLOR_RGB2BGR)
        if isinstance(source, np.ndarray):
            return source
        raise TypeError(f"Unsupported type: {type(source)}")

    # ── Merge regions into reading-order text ─────────────────────────────────

    def _merge_regions(self, regions: list[TextRegion]) -> str:
        """
        Sort regions top-to-bottom, left-to-right (like a screen reader)
        and join into a single plain-text string.
        """
        # Sort by vertical position first (y), then horizontal (x)
        sorted_regions = sorted(regions, key=lambda r: (r.bbox[1], r.bbox[0]))
        return "\n".join(r.text for r in sorted_regions if r.text)

    # ── Public parse ──────────────────────────────────────────────────────────

    def parse(self, source) -> ParseResult:
        """
        Parse a screenshot and return a structured ParseResult.

        Args:
            source: File path (str/Path), PIL Image, or numpy array.

        Returns:
            ParseResult with .text, .regions, .engine, .mean_confidence
        """
        image = self._load_image(source)

        log.info("Parsing with %s …", self.engine_name)
        all_regions = self._engine.parse(image)

        # Filter low-confidence detections
        regions = [r for r in all_regions if r.confidence >= self._min_conf]

        # Sort by accessibility priority, then position
        regions.sort(key=lambda r: (r.priority, r.bbox[1], r.bbox[0]))

        merged_text = self._merge_regions(regions)
        mean_conf   = (
            sum(r.confidence for r in regions) / len(regions)
            if regions else 0.0
        )

        log.info(
            "Found %d regions, mean conf %.1f%% via %s",
            len(regions), mean_conf, self.engine_name,
        )

        return ParseResult(
            text=merged_text,
            regions=regions,
            engine=self.engine_name,
            mean_confidence=mean_conf,
        )

    def parse_to_braille_payload(
        self,
        source,
        line_length: int = 20,
        grade: int = 1,
    ) -> dict:
        """
        End-to-end: screenshot → AI parse → Braille payload dict.
        Ready to POST to ESP32.
        """
        sys.path.insert(0, str(Path(__file__).parent.parent / "backend"))
        from braille_converter import to_payload

        result = self.parse(source)
        payload = to_payload(result.text, line_length=line_length, grade=grade)
        payload["engine"]     = result.engine
        payload["confidence"] = round(result.mean_confidence, 1)
        return payload


# ── CLI ────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys as _sys
    logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")

    path = _sys.argv[1] if len(_sys.argv) > 1 else "screenshot.png"
    parser = AIScreenParser()
    result = parser.parse(path)

    print(f"Engine     : {result.engine}")
    print(f"Confidence : {result.mean_confidence:.1f}%")
    print(f"Regions    : {len(result.regions)}")
    print("─── Merged Text ──────────────────────────────────────")
    print(result.text)
    print("──────────────────────────────────────────────────────")

    print("\n── UI Regions (priority order) ───────────────────────")
    for r in result.regions[:10]:
        print(f"  [{r.type:12s}] conf={r.confidence:5.1f}%  \"{r.text[:60]}\"")
