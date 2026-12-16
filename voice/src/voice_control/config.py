"""Configuration for voice-control."""

from __future__ import annotations

import os
from dataclasses import dataclass


DEFAULT_LIVE_MODEL = "gemini-4-live"
DEFAULT_PLANNER_MODEL = "gemini-4-neon"


@dataclass
class Settings:
    api_key: str = ""
    model: str = DEFAULT_LIVE_MODEL
    planner_model: str = DEFAULT_PLANNER_MODEL
    planner_max_steps: int = 8
    voice_name: str = "Aoede"
    fps: float = 1.0
    max_frame_width: int = 1280
    jpeg_quality: int = 75
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000
    audio_chunk_ms: int = 40
    dry_run: bool = False
    confirm_sensitive: bool = True
    double_esc_window_s: float = 0.45
    hands_free: bool = False
    two_brain: bool = False
    vad_rms_threshold: float = 800.0
    vad_silence_ms: int = 900
    mute_sfx: bool = False

    @classmethod
    def from_env(
        cls,
        *,
        model: str | None = None,
        planner_model: str | None = None,
        fps: float | None = None,
        dry_run: bool = False,
        confirm_sensitive: bool = True,
        hands_free: bool = False,
        two_brain: bool = False,
        vad_rms_threshold: float = 800.0,
        mute_sfx: bool = False,
    ) -> "Settings":
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
        resolved_model = model or os.getenv("GEMINI_LIVE_MODEL") or DEFAULT_LIVE_MODEL
        resolved_planner = (
            planner_model or os.getenv("GEMINI_PLANNER_MODEL") or DEFAULT_PLANNER_MODEL
        )
        return cls(
            api_key=api_key,
            model=resolved_model,
            planner_model=resolved_planner,
            fps=fps if fps is not None else 1.0,
            dry_run=dry_run,
            confirm_sensitive=confirm_sensitive,
            hands_free=hands_free,
            two_brain=two_brain,
            vad_rms_threshold=vad_rms_threshold,
            mute_sfx=mute_sfx,
        )
