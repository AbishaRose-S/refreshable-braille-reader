"""
braille.py
----------
Full Grade-1 Braille conversion module.
Covers: lowercase letters, capital prefix, digits (number indicator),
common punctuation, and line-wrapping for physical display output.
"""

# ── Braille cell definitions ──────────────────────────────────────────────────

LETTERS: dict[str, str] = {
    "a": "⠁", "b": "⠃", "c": "⠉", "d": "⠙", "e": "⠑",
    "f": "⠋", "g": "⠛", "h": "⠓", "i": "⠊", "j": "⠚",
    "k": "⠅", "l": "⠇", "m": "⠍", "n": "⠝", "o": "⠕",
    "p": "⠏", "q": "⠟", "r": "⠗", "s": "⠎", "t": "⠞",
    "u": "⠥", "v": "⠧", "w": "⠺", "x": "⠭", "y": "⠽", "z": "⠵",
}

# Digits reuse letter cells but are preceded by the number indicator ⠼
DIGITS: dict[str, str] = {
    "1": "⠁", "2": "⠃", "3": "⠉", "4": "⠙", "5": "⠑",
    "6": "⠋", "7": "⠛", "8": "⠓", "9": "⠊", "0": "⠚",
}

# Special / punctuation cells
PUNCTUATION: dict[str, str] = {
    " ": " ",
    ".": "⠲",
    ",": "⠂",
    ";": "⠆",
    ":": "⠒",
    "!": "⠖",
    "?": "⠦",
    "'": "⠄",
    "-": "⠤",
    "(": "⠦",
    ")": "⠴",
    "/": "⠌",
    "@": "⠈",
    "#": "⠼",
    "&": "⠯",
    "*": "⠔",
    "\"": "⠶",
    "\n": "\n",
    "\t": "  ",   # tab → two spaces
}

# Braille indicator prefixes
CAPITAL_PREFIX = "⠠"   # precedes a capital letter
NUMBER_PREFIX  = "⠼"   # precedes a digit sequence


# ── Core conversion ───────────────────────────────────────────────────────────

def text_to_braille(text: str) -> str:
    """
    Convert a plain-text string to Grade-1 Braille Unicode.

    Rules applied:
    - Uppercase letters get a capital-prefix cell (⠠) before their cell.
    - Digit runs get a single number-indicator (⠼) at the start of the run.
    - Known punctuation is mapped; unknown characters are silently skipped.
    """
    result: list[str] = []
    in_number_mode = False

    for char in text:
        if char.isdigit():
            if not in_number_mode:
                result.append(NUMBER_PREFIX)
                in_number_mode = True
            result.append(DIGITS[char])

        elif char.isalpha():
            in_number_mode = False
            if char.isupper():
                result.append(CAPITAL_PREFIX)
            result.append(LETTERS.get(char.lower(), ""))

        elif char in PUNCTUATION:
            in_number_mode = False
            result.append(PUNCTUATION[char])

        else:
            # Unknown character — skip gracefully
            in_number_mode = False

    return "".join(result)


# ── Display formatting ────────────────────────────────────────────────────────

def wrap_braille(braille_text: str, line_length: int = 20) -> list[str]:
    """
    Split Braille output into lines of `line_length` cells each,
    respecting existing newlines in the source text.

    Args:
        braille_text:  The raw Braille Unicode string.
        line_length:   Characters per physical display row (default 20).

    Returns:
        A list of line strings, each ≤ line_length Braille cells.
    """
    lines: list[str] = []
    for paragraph in braille_text.split("\n"):
        if paragraph == "":
            lines.append("")
            continue
        for i in range(0, len(paragraph), line_length):
            lines.append(paragraph[i : i + line_length])
    return lines


def braille_to_display_payload(text: str, line_length: int = 20) -> dict:
    """
    End-to-end helper: converts text → Braille → formatted line list.

    Returns a dict ready to be JSON-serialised and sent to the ESP32:
    {
        "raw":   "<full braille string>",
        "lines": ["<line1>", "<line2>", ...],
        "line_count": <int>
    }
    """
    raw = text_to_braille(text)
    lines = wrap_braille(raw, line_length)
    return {
        "raw": raw,
        "lines": lines,
        "line_count": len(lines),
    }


# ── Quick self-test ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    samples = [
        "Hello World",
        "Python 3.12",
        "OCR → Braille → ESP32",
        "The quick brown fox jumps over the lazy dog.",
    ]
    for s in samples:
        payload = braille_to_display_payload(s, line_length=20)
        print(f"Input : {s}")
        print(f"Braille: {payload['raw']}")
        for i, line in enumerate(payload["lines"], 1):
            print(f"  Line {i}: {line}")
        print()
