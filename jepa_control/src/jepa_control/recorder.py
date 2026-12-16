"""Passive macOS trajectory recorder: captures (frame_t, discrete_ISA_action, frame_{t+1}) episodes.

Records reward-free macOS usage into INTACT-JEPA compatible .npz datasets using Quartz
hardware event state + downscaled screen frames.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
import time

import numpy as np
from PIL import Image
import Quartz

from .isa import Instruction, Opcode


def _capture_rgb_array(size: int = 64) -> np.ndarray:
    """Capture main macOS display as a compact (3, size, size) uint8 CHW array."""
    fd, tmp_path = tempfile.mkstemp(prefix="jepa_rec_", suffix=".jpg")
    os.close(fd)
    try:
        subprocess.run(
            ["screencapture", "-x", "-C", "-m", "-t", "jpg", tmp_path],
            capture_output=True,
            timeout=5,
            check=True,
        )
        with Image.open(tmp_path) as img:
            img = img.convert("RGB").resize((size, size), Image.Resampling.BILINEAR)
            arr = np.asarray(img, dtype=np.uint8)  # HWC
            return np.transpose(arr, (2, 0, 1))  # CHW
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _cursor_bins() -> tuple[int, int]:
    bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    sw, sh = float(bounds.size.width), float(bounds.size.height)
    loc = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    nx = (float(loc.x) / max(1.0, sw)) * 1000.0
    ny = (float(loc.y) / max(1.0, sh)) * 1000.0
    return Instruction.quantize_norm(nx, ny)


def record_session(seconds: float = 15.0, fps: float = 2.0, img_size: int = 64, out_path: str = "mac_episode.npz") -> str:
    """Record live macOS frames + left-click/scroll/idle ISA actions to an .npz episode."""
    interval = 1.0 / max(0.5, fps)
    obs_list: list[np.ndarray] = []
    act_list: list[tuple[int, int, int]] = []
    ts_list: list[float] = []

    print(f"📹 Recording macOS trajectory for {seconds:.1f}s at {fps:.1f} fps -> {out_path}")
    end_t = time.monotonic() + seconds
    prev_mouse_down = False

    while time.monotonic() < end_t:
        t0 = time.monotonic()
        frame = _capture_rgb_array(size=img_size)
        left_down = bool(
            Quartz.CGEventSourceButtonState(
                Quartz.kCGEventSourceStateCombinedSessionState,
                Quartz.kCGMouseButtonLeft,
            )
        )
        if left_down and not prev_mouse_down:
            xb, yb = _cursor_bins()
            inst = Instruction(Opcode.CLICK, xb, yb)
        else:
            inst = Instruction(Opcode.NOOP, 0, 0)
        prev_mouse_down = left_down

        obs_list.append(frame)
        act_list.append(inst.to_tuple())
        ts_list.append(t0)

        sleep_s = interval - (time.monotonic() - t0)
        if sleep_s > 0:
            time.sleep(sleep_s)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    np.savez_compressed(
        out_path,
        obs=np.stack(obs_list, axis=0),          # [T, 3, H, W] uint8
        actions=np.array(act_list, dtype=np.int64),  # [T, 3] (opcode, x_bin, y_bin)
        timestamps=np.array(ts_list, dtype=np.float64),
    )
    print(f"✅ Saved {len(obs_list)} frames to {out_path}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Record macOS desktop trajectories into Discrete-ISA .npz format.")
    parser.add_argument("--seconds", type=float, default=15.0)
    parser.add_argument("--fps", type=float, default=2.0)
    parser.add_argument("--size", type=int, default=64)
    parser.add_argument("--out", default="data/mac_episode.npz")
    args = parser.parse_args()
    record_session(seconds=args.seconds, fps=args.fps, img_size=args.size, out_path=args.out)


if __name__ == "__main__":
    main()
