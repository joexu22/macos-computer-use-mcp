"""Quiet procedural UI cues: cached mono, 24 kHz, little-endian int16 PCM."""

from functools import lru_cache

import numpy as np


SAMPLE_RATE = 24000


def _tone(hz: float, seconds: float, *, end_hz: float | None = None) -> np.ndarray:
    t = np.arange(round(seconds * SAMPLE_RATE), dtype=np.float64) / SAMPLE_RATE
    sweep = ((end_hz if end_hz is not None else hz) - hz) / seconds
    wave = np.sin(2 * np.pi * (hz * t + 0.5 * sweep * t * t))
    # Short attack and soft release eliminate clicks at every note boundary.
    envelope = np.minimum(t / 0.004, 1.0) * np.minimum((seconds - t) / 0.018, 1.0)
    envelope *= np.exp(-2.5 * t / seconds)
    wave *= envelope
    wave[0] = wave[-1] = 0.0
    return wave


def _pcm(*notes: np.ndarray, gain: float = 0.16) -> bytes:
    return np.rint(np.clip(np.concatenate(notes) * gain, -1, 1) * 32767).astype("<i2").tobytes()


@lru_cache(maxsize=1)
def sfx_listen_start() -> bytes:
    """Soft rising two-tone lock-on (110 ms)."""
    return _pcm(_tone(660, 0.045), _tone(990, 0.065), gain=0.12)


@lru_cache(maxsize=1)
def sfx_listen_send() -> bytes:
    """Light, crisp send tick (35 ms)."""
    return _pcm(_tone(1900, 0.035, end_hz=1200), gain=0.13)


@lru_cache(maxsize=1)
def sfx_action_hit() -> bytes:
    """Compact hitmarker/confirmation blip (60 ms)."""
    return _pcm(_tone(1200, 0.060, end_hz=1650))


@lru_cache(maxsize=1)
def sfx_action_fail() -> bytes:
    """Gentle low double-thud (180 ms)."""
    return _pcm(_tone(190, 0.070, end_hz=130), np.zeros(720), _tone(150, 0.080, end_hz=100))


@lru_cache(maxsize=1)
def sfx_kill_switch() -> bytes:
    """Clean descending power-down (160 ms)."""
    return _pcm(_tone(720, 0.160, end_hz=180), gain=0.14)
