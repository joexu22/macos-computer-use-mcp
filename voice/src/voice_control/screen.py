"""macOS screen capture and Retina-safe normalized coordinate mapping."""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
from dataclasses import dataclass

from PIL import Image
import Quartz


@dataclass(frozen=True)
class ScreenFrame:
    jpeg_bytes: bytes
    logical_width: float
    logical_height: float
    encoded_width: int
    encoded_height: int


def get_logical_screen_size() -> tuple[float, float]:
    """Return main display size in macOS logical points (the coordinate space of CGEvent)."""
    bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return float(bounds.size.width), float(bounds.size.height)


def norm_to_logical(x_norm: float, y_norm: float) -> tuple[float, float]:
    """Convert normalized 0..1000 coordinates to macOS logical points."""
    width, height = get_logical_screen_size()
    x_clamped = max(0.0, min(1000.0, float(x_norm)))
    y_clamped = max(0.0, min(1000.0, float(y_norm)))
    return (x_clamped / 1000.0) * width, (y_clamped / 1000.0) * height


def capture_screen(max_width: int = 1280, jpeg_quality: int = 75) -> ScreenFrame:
    """Capture the main macOS display (including cursor) and resize to JPEG bytes."""
    logical_w, logical_h = get_logical_screen_size()
    fd, tmp_path = tempfile.mkstemp(prefix="vc_frame_", suffix=".jpg")
    os.close(fd)
    try:
        # -x: silent, -C: include cursor, -m: main display only, -t jpg: JPEG
        proc = subprocess.run(
            ["screencapture", "-x", "-C", "-m", "-t", "jpg", tmp_path],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"screencapture failed (code {proc.returncode}): {proc.stderr.strip()}"
            )

        with Image.open(tmp_path) as img:
            img = img.convert("RGB")
            if img.width > max_width:
                scale = max_width / float(img.width)
                new_size = (max_width, max(1, int(img.height * scale)))
                img = img.resize(new_size, Image.Resampling.BILINEAR)
            enc_w, enc_h = img.size
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=jpeg_quality, optimize=False)
            jpeg_bytes = buf.getvalue()
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    return ScreenFrame(
        jpeg_bytes=jpeg_bytes,
        logical_width=logical_w,
        logical_height=logical_h,
        encoded_width=enc_w,
        encoded_height=enc_h,
    )
