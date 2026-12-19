"""macOS screen capture and Retina-safe normalized coordinate mapping."""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image, ImageDraw
import Quartz

from .a11y import UIElementInfo, capture_som_elements

if TYPE_CHECKING:
    from .observation import ObservationStore


@dataclass(frozen=True)
class ScreenFrame:
    jpeg_bytes: bytes
    logical_width: float
    logical_height: float
    encoded_width: int
    encoded_height: int
    frame_id: int | None = None
    raw_rgb: np.ndarray | None = None


def get_logical_screen_size() -> tuple[float, float]:
    """Return main display size in macOS logical points (the coordinate space of CGEvent)."""
    bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return float(bounds.size.width), float(bounds.size.height)


def get_cursor_norm() -> tuple[int, int]:
    """Return current cursor position in normalized 0..1000 coordinates."""
    w, h = get_logical_screen_size()
    loc = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    nx = int(round(max(0.0, min(1000.0, (float(loc.x) / max(1.0, w)) * 1000.0))))
    ny = int(round(max(0.0, min(1000.0, (float(loc.y) / max(1.0, h)) * 1000.0))))
    return nx, ny


def _draw_coordinate_grid(img: Image.Image) -> Image.Image:
    """Draw a subtle 0..1000 coordinate grid + live cursor crosshair for accurate VLM clicking."""
    w, h = img.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Subtle grid lines every 100 normalized units
    for v in range(100, 1000, 100):
        x = int(round((v / 1000.0) * w))
        y = int(round((v / 1000.0) * h))
        draw.line([(x, 0), (x, h)], fill=(0, 220, 255, 65), width=1)
        draw.line([(0, y), (w, y)], fill=(0, 220, 255, 65), width=1)

        # Compact high-contrast axis labels
        lbl = str(v)
        draw.rectangle([(x + 2, 2), (x + 28, 15)], fill=(0, 0, 0, 170))
        draw.text((x + 4, 3), lbl, fill=(0, 240, 255, 240))
        draw.rectangle([(2, y + 2), (28, y + 15)], fill=(0, 0, 0, 170))
        draw.text((4, y + 3), lbl, fill=(0, 240, 255, 240))

    # Live cursor crosshair + exact (x, y) tag
    try:
        cx_n, cy_n = get_cursor_norm()
        cx = int(round((cx_n / 1000.0) * w))
        cy = int(round((cy_n / 1000.0) * h))
        r = 10
        draw.ellipse([(cx - r, cy - r), (cx + r, cy + r)], outline=(255, 40, 120, 235), width=2)
        draw.line([(cx - r - 4, cy), (cx + r + 4, cy)], fill=(255, 40, 120, 235), width=1)
        draw.line([(cx, cy - r - 4), (cx, cy + r + 4)], fill=(255, 40, 120, 235), width=1)
        tag = f"({cx_n},{cy_n})"
        tx = min(w - 64, cx + 14)
        ty = max(18, min(h - 18, cy - 8))
        draw.rectangle([(tx - 2, ty - 1), (tx + 56, ty + 13)], fill=(0, 0, 0, 200))
        draw.text((tx, ty), tag, fill=(255, 90, 160, 255))
    except Exception:
        pass

    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def norm_to_logical(x_norm: float, y_norm: float) -> tuple[float, float]:
    """Convert normalized 0..1000 coordinates to macOS logical points."""
    width, height = get_logical_screen_size()
    x_clamped = max(0.0, min(1000.0, float(x_norm)))
    y_clamped = max(0.0, min(1000.0, float(y_norm)))
    return (x_clamped / 1000.0) * width, (y_clamped / 1000.0) * height


def _draw_som_badges(img: Image.Image, elements: dict[int, UIElementInfo]) -> Image.Image:
    """Draw numbered Set-of-Mark badges [1..N] at exact Accessibility element centers."""
    if not elements:
        return img
    w, h = img.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    for idx, el in elements.items():
        cx = int(round((el.cx / 1000.0) * w))
        cy = int(round((el.cy / 1000.0) * h))
        # Tiny anchor dot at the exact click center
        draw.ellipse([(cx - 3, cy - 3), (cx + 3, cy + 3)], fill=(255, 210, 40, 235))

        tag = str(idx)
        tw = 9 + 6 * len(tag)
        th = 14
        bx = max(2, min(w - tw - 2, cx - tw // 2))
        by = max(2, min(h - th - 2, cy - th - 4))
        draw.rounded_rectangle(
            [(bx, by), (bx + tw, by + th)],
            radius=3,
            fill=(255, 200, 30, 230),
            outline=(15, 18, 24, 245),
            width=1,
        )
        draw.text((bx + 4, by + 1), tag, fill=(10, 12, 16, 255))

    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def capture_screen(
    max_width: int = 1280,
    jpeg_quality: int = 75,
    annotate_grid: bool = True,
    annotate_som: bool = True,
    observation_store: ObservationStore | None = None,
) -> ScreenFrame:
    """Capture the main macOS display (including cursor) and resize to JPEG bytes."""
    logical_w, logical_h = get_logical_screen_size()
    som_elements = capture_som_elements(max_elements=40) if annotate_som else {}
    raw_rgb: np.ndarray | None = None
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
            raw_rgb = np.asarray(img, dtype=np.uint8)
            if annotate_grid:
                img = _draw_coordinate_grid(img)
            if som_elements:
                img = _draw_som_badges(img, som_elements)
            enc_w, enc_h = img.size
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=jpeg_quality, optimize=False)
            jpeg_bytes = buf.getvalue()
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    frame_id: int | None = None
    if observation_store is not None:
        from .observation import frontmost_app_info, snapshot_windows

        f_pid, f_app, f_bundle = frontmost_app_info()
        obs = observation_store.record(
            logical_width=logical_w,
            logical_height=logical_h,
            encoded_width=enc_w,
            encoded_height=enc_h,
            raw_rgb=raw_rgb,
            frontmost_pid=f_pid,
            frontmost_app=f_app,
            frontmost_bundle_id=f_bundle,
            windows=snapshot_windows(),
            som_elements=som_elements,
        )
        frame_id = obs.frame_id

    return ScreenFrame(
        jpeg_bytes=jpeg_bytes,
        logical_width=logical_w,
        logical_height=logical_h,
        encoded_width=enc_w,
        encoded_height=enc_h,
        frame_id=frame_id,
        raw_rgb=raw_rgb,
    )
