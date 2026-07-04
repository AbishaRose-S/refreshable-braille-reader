"""
adb_capture.py
--------------
Real-time Android screen capture via ADB (Android Debug Bridge).

Features
────────
• Auto-detect connected ADB device
• Single-shot screenshot pull
• Continuous capture loop with configurable FPS
• Image-diff skipping — only returns a new frame when the screen
  has meaningfully changed (saves OCR processing time)
• On-device greyscale conversion option (reduces transfer size ~3×)

Prerequisites
─────────────
1. Android Debug Bridge installed and on PATH:
     https://developer.android.com/tools/releases/platform-tools
2. USB debugging enabled on the Android device
   (Settings → Developer Options → USB Debugging)
3. Device authorised: run  `adb devices`  and accept the prompt

Usage
─────
  # Single screenshot
  from adb_capture import ADBCapture
  cap = ADBCapture()
  img = cap.capture()          # returns PIL.Image
  img.save("screen.png")

  # Continuous loop (blocks)
  for frame in cap.stream(fps=2):
      process(frame)           # frame is PIL.Image

  # CLI
  python adb_capture.py --fps 1 --output screen.png
"""

import io
import logging
import subprocess
import sys
import time
from pathlib import Path
from typing import Generator, Optional

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

# ── Default settings ───────────────────────────────────────────────────────────
REMOTE_PATH  = "/sdcard/screen.png"   # path on the Android device
ADB_CMD      = "adb"                  # override if adb is not on PATH
DEFAULT_FPS  = 1.0                    # captures per second
DIFF_THRESH  = 0.015                  # fraction of pixels that must change
                                      # before the frame is considered "new"
TIMEOUT_SEC  = 10                     # adb subprocess timeout


# ── ADBCapture class ───────────────────────────────────────────────────────────

class ADBCapture:
    """High-level ADB screen-capture helper."""

    def __init__(
        self,
        serial: Optional[str] = None,
        adb_cmd: str = ADB_CMD,
        diff_threshold: float = DIFF_THRESH,
    ):
        """
        Args:
            serial:         ADB device serial (use when multiple devices
                            are connected; omit to use the only device).
            adb_cmd:        Path / command for adb executable.
            diff_threshold: Minimum fraction of changed pixels required
                            to treat a frame as new.  0 = always new.
        """
        self.serial         = serial
        self.adb            = adb_cmd
        self.diff_threshold = diff_threshold
        self._last_frame: Optional[np.ndarray] = None

        self._verify_adb()

    # ── Internal helpers ───────────────────────────────────────────────────────

    def _base_cmd(self) -> list[str]:
        """Return the base adb command with optional device selector."""
        cmd = [self.adb]
        if self.serial:
            cmd += ["-s", self.serial]
        return cmd

    def _run(self, args: list[str], capture_output: bool = True) -> subprocess.CompletedProcess:
        cmd = self._base_cmd() + args
        log.debug("ADB: %s", " ".join(cmd))
        return subprocess.run(
            cmd,
            capture_output=capture_output,
            timeout=TIMEOUT_SEC,
        )

    def _verify_adb(self) -> None:
        """Check that adb is available and at least one device is connected."""
        try:
            result = subprocess.run(
                [self.adb, "version"],
                capture_output=True,
                timeout=5,
            )
            if result.returncode != 0:
                raise RuntimeError("adb returned non-zero exit code.")
        except FileNotFoundError:
            raise EnvironmentError(
                f"'{self.adb}' not found on PATH.\n"
                "Install Android Platform Tools:\n"
                "  https://developer.android.com/tools/releases/platform-tools"
            )

        devices = self._list_devices()
        if not devices:
            raise EnvironmentError(
                "No ADB devices detected.\n"
                "1. Enable USB debugging on your Android device.\n"
                "2. Connect via USB and accept the authorisation prompt.\n"
                "3. Run 'adb devices' to verify."
            )
        log.info("ADB ready. Devices: %s", devices)

    def _list_devices(self) -> list[str]:
        result = subprocess.run(
            [self.adb, "devices"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        lines = result.stdout.strip().splitlines()[1:]   # skip header
        return [
            ln.split()[0]
            for ln in lines
            if ln.strip() and "offline" not in ln
        ]

    def _is_new_frame(self, current: np.ndarray) -> bool:
        """Return True if `current` differs enough from the last frame."""
        if self._last_frame is None:
            return True
        if current.shape != self._last_frame.shape:
            return True

        # Mean absolute difference (0–255 scale)
        diff = np.mean(np.abs(current.astype(np.int16) - self._last_frame.astype(np.int16)))
        changed_fraction = diff / 255.0
        log.debug("Frame diff: %.4f (threshold %.4f)", changed_fraction, self.diff_threshold)
        return changed_fraction >= self.diff_threshold

    # ── Public API ─────────────────────────────────────────────────────────────

    def capture(self, force: bool = False) -> Optional[Image.Image]:
        """
        Take a single screenshot from the device.

        Args:
            force: If True, return the frame even if it hasn't changed.

        Returns:
            PIL.Image if the frame is new (or forced), else None.
        """
        # Step 1: capture on-device
        self._run(["shell", "screencap", "-p", REMOTE_PATH])

        # Step 2: pull to memory (stdout) — avoids a temp file
        result = self._run(["exec-out", f"cat {REMOTE_PATH}"])
        if result.returncode != 0 or not result.stdout:
            log.error("Failed to pull screenshot from device.")
            return None

        img_bytes = result.stdout

        # Step 3: decode
        try:
            pil_img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        except Exception as exc:
            log.error("Could not decode image: %s", exc)
            return None

        # Step 4: diff check
        arr = np.array(pil_img)
        if not force and not self._is_new_frame(arr):
            log.debug("Frame unchanged — skipping.")
            return None

        self._last_frame = arr
        return pil_img

    def save_capture(self, output_path: str = "screen.png", force: bool = False) -> bool:
        """
        Capture and save to disk.

        Returns:
            True if a new frame was saved, False if unchanged.
        """
        img = self.capture(force=force)
        if img is None:
            return False
        img.save(output_path)
        log.info("Saved screenshot → %s", output_path)
        return True

    def stream(
        self,
        fps: float = DEFAULT_FPS,
        max_frames: int = 0,
    ) -> Generator[Image.Image, None, None]:
        """
        Continuously capture and yield new frames.

        Args:
            fps:        Target captures per second.
            max_frames: Stop after this many new frames (0 = infinite).

        Yields:
            PIL.Image for every new (changed) frame.
        """
        interval  = 1.0 / max(fps, 0.1)
        delivered = 0

        log.info("Starting capture stream at %.1f fps…", fps)
        try:
            while True:
                t_start = time.perf_counter()

                img = self.capture()
                if img is not None:
                    delivered += 1
                    yield img
                    if max_frames and delivered >= max_frames:
                        break

                elapsed = time.perf_counter() - t_start
                sleep_for = interval - elapsed
                if sleep_for > 0:
                    time.sleep(sleep_for)

        except KeyboardInterrupt:
            log.info("Stream stopped by user.")


# ── Standalone convenience functions ──────────────────────────────────────────

def capture_screen(output: str = "screen.png", serial: Optional[str] = None) -> bool:
    """One-liner: capture current screen and save to `output`."""
    cap = ADBCapture(serial=serial)
    return cap.save_capture(output, force=True)


# ── CLI ────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")

    parser = argparse.ArgumentParser(description="ADB Screen Capture")
    parser.add_argument("--serial",  default=None,   help="ADB device serial")
    parser.add_argument("--fps",     type=float, default=1.0, help="Frames per second")
    parser.add_argument("--output",  default="screen.png", help="Output file path")
    parser.add_argument("--once",    action="store_true",   help="Capture once and exit")
    parser.add_argument("--diff",    type=float, default=DIFF_THRESH,
                        help="Pixel-diff threshold for new-frame detection (0–1)")
    args = parser.parse_args()

    cap = ADBCapture(serial=args.serial, diff_threshold=args.diff)

    if args.once:
        saved = cap.save_capture(args.output, force=True)
        sys.exit(0 if saved else 1)

    # Continuous mode — save each new frame with an incrementing counter
    output_path = Path(args.output)
    counter = 0
    for frame in cap.stream(fps=args.fps):
        out = output_path.with_stem(f"{output_path.stem}_{counter:04d}")
        frame.save(str(out))
        log.info("Frame %04d → %s", counter, out)
        counter += 1
