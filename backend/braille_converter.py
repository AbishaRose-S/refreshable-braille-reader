"""
braille_converter.py
--------------------
Clean, hackathon-ready interface for text → Braille conversion.

Builds on braille.py's core engine and adds:
  • Chunk-based streaming conversion (for long documents)
  • Per-word and per-line metadata (useful for navigation)
  • Grade-2 contraction stub (pluggable via LOUIS_PATH env var)
  • Serialisation helpers for JSON / ESP32 payloads
"""

import logging
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).parent))
from braille import (
    CAPITAL_PREFIX,
    DIGITS,
    LETTERS,
    NUMBER_PREFIX,
    PUNCTUATION,
    text_to_braille,
    wrap_braille,
    braille_to_display_payload,
)

log = logging.getLogger(__name__)

# ── Grade-2 contraction support (optional, requires liblouis) ─────────────────
_LOUIS_AVAILABLE = False
try:
    import louis  # type: ignore  # pip install pylouis
    _LOUIS_AVAILABLE = True
    log.info("liblouis detected — Grade-2 contractions available.")
except ImportError:
    pass

LOUIS_TABLE = os.environ.get("LOUIS_TABLE", "en-ueb-g2.ctb")


# ── Data classes ───────────────────────────────────────────────────────────────

@dataclass
class BrailleWord:
    """A single word with its Braille representation."""
    original:  str
    braille:   str
    position:  int          # character index in the original text


@dataclass
class BrailleLine:
    """A display-ready line (≤ line_length cells)."""
    index:    int
    content:  str           # Braille cell string
    length:   int = field(init=False)

    def __post_init__(self):
        self.length = len(self.content)


@dataclass
class ConversionResult:
    """Full output of a text-to-Braille conversion."""
    original_text:  str
    raw_braille:    str
    lines:          list[BrailleLine]
    words:          list[BrailleWord]
    cell_count:     int
    line_count:     int
    grade:          int = 1

    def to_esp32_payload(self) -> dict:
        """Return dict ready to JSON-serialise and POST to ESP32."""
        return {
            "raw":        self.raw_braille,
            "lines":      [ln.content for ln in self.lines],
            "line_count": self.line_count,
        }

    def to_dict(self) -> dict:
        return {
            "original_text": self.original_text,
            "raw_braille":   self.raw_braille,
            "lines":         [asdict(ln) for ln in self.lines],
            "cell_count":    self.cell_count,
            "line_count":    self.line_count,
            "grade":         self.grade,
        }


# ── Grade-2 helper ─────────────────────────────────────────────────────────────

def _grade2_braille(text: str) -> str:
    """
    Convert text to Grade-2 (contracted) Braille via liblouis.
    Falls back silently to Grade-1 if liblouis is unavailable.
    """
    if not _LOUIS_AVAILABLE:
        log.debug("Grade-2 requested but liblouis not installed — using Grade-1.")
        return text_to_braille(text)
    try:
        # louis.translateString returns a unicode Braille string
        return louis.translateString([LOUIS_TABLE], text)
    except Exception as exc:
        log.warning("Grade-2 conversion failed (%s) — falling back to Grade-1.", exc)
        return text_to_braille(text)


# ── Core converter ─────────────────────────────────────────────────────────────

def convert(
    text: str,
    *,
    line_length: int  = 20,
    grade:       int  = 1,
    word_map:    bool = False,
) -> ConversionResult:
    """
    Convert `text` to Braille and return a full ConversionResult.

    Args:
        text:        Input plain text.
        line_length: Braille cells per physical display row.
        grade:       1 = Grade-1 (uncontracted), 2 = Grade-2 (contracted).
        word_map:    If True, also compute per-word Braille mapping.

    Returns:
        ConversionResult instance.
    """
    if not text:
        return ConversionResult(
            original_text="", raw_braille="",
            lines=[], words=[],
            cell_count=0, line_count=0, grade=grade,
        )

    # ── Braille conversion ─────────────────────────────────────────────────────
    if grade == 2:
        raw = _grade2_braille(text)
    else:
        raw = text_to_braille(text)

    # ── Line wrapping ──────────────────────────────────────────────────────────
    raw_lines = wrap_braille(raw, line_length)
    braille_lines = [
        BrailleLine(index=i, content=ln)
        for i, ln in enumerate(raw_lines)
    ]

    # ── Per-word map (optional) ────────────────────────────────────────────────
    word_objects: list[BrailleWord] = []
    if word_map:
        for m in re.finditer(r"\S+", text):
            w_text    = m.group()
            w_braille = text_to_braille(w_text)
            word_objects.append(BrailleWord(
                original=w_text,
                braille=w_braille,
                position=m.start(),
            ))

    return ConversionResult(
        original_text=text,
        raw_braille=raw,
        lines=braille_lines,
        words=word_objects,
        cell_count=len(raw),
        line_count=len(braille_lines),
        grade=grade,
    )


# ── Streaming / chunk conversion ───────────────────────────────────────────────

def convert_chunks(
    text: str,
    *,
    chunk_size:  int  = 500,
    line_length: int  = 20,
    grade:       int  = 1,
):
    """
    Generator that yields ConversionResult for each `chunk_size`-character
    chunk of `text`.  Useful for long documents to avoid memory spikes.

    Yields:
        ConversionResult per chunk.
    """
    for i in range(0, len(text), chunk_size):
        chunk = text[i : i + chunk_size]
        yield convert(chunk, line_length=line_length, grade=grade)


# ── Quick helpers ──────────────────────────────────────────────────────────────

def to_raw(text: str, grade: int = 1) -> str:
    """Return just the raw Braille Unicode string."""
    return convert(text, grade=grade).raw_braille


def to_lines(text: str, line_length: int = 20, grade: int = 1) -> list[str]:
    """Return a list of Braille line strings."""
    return [ln.content for ln in convert(text, line_length=line_length, grade=grade).lines]


def to_payload(text: str, line_length: int = 20, grade: int = 1) -> dict:
    """Return ESP32-ready payload dict."""
    return convert(text, line_length=line_length, grade=grade).to_esp32_payload()


# ── CLI self-test ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    samples = [
        ("Hello, World!", 1),
        ("Python 3.12 — OCR to Braille pipeline.", 1),
        ("The quick brown fox jumps over the lazy dog.", 1),
    ]
    for txt, g in samples:
        result = convert(txt, line_length=20, grade=g, word_map=True)
        print(f"Input  : {result.original_text}")
        print(f"Grade  : {result.grade}")
        print(f"Cells  : {result.cell_count}")
        print(f"Braille: {result.raw_braille}")
        for ln in result.lines:
            print(f"  [{ln.index:02d}] {ln.content}")
        print()
