"""Configuration for voice-control."""

from __future__ import annotations

import os
from dataclasses import dataclass


DUPLEX_MODEL = "gemini-live-duplex-1"
LIVE_1_MODEL = "gemini-live-1"
DEFAULT_LIVE_MODEL = DUPLEX_MODEL
DEFAULT_PLANNER_MODEL = "gemini-4-neon"
DEFAULT_DEEPSEEK_MODEL = "deepseek-v4-pro"
DEEPSEEK_FLASH_MODEL = "deepseek-flash"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"


def is_deepseek_model(model: str) -> bool:
    """Return True if the model is a DeepSeek API model (e.g. deepseek-v4-pro, deepseek-flash)."""
    norm = (model or "").strip().lower().removeprefix("models/")
    return norm.startswith("deepseek")


def is_live_interactions_model(model: str) -> bool:
    """Return True if the model uses the v1beta Live Interactions API."""
    norm = model.strip().lower().removeprefix("models/")
    return norm in {DUPLEX_MODEL, LIVE_1_MODEL} or norm.startswith("gemini-live-")


def is_duplex_model(model: str) -> bool:
    """Return True if the model is a full-duplex continuous-stream model."""
    norm = model.strip().lower().removeprefix("models/")
    return norm == DUPLEX_MODEL or "duplex" in norm


@dataclass
class Settings:
    api_key: str = ""
    deepseek_api_key: str = ""
    deepseek_base_url: str = DEFAULT_DEEPSEEK_BASE_URL
    model: str = DEFAULT_LIVE_MODEL
    planner_model: str = DEFAULT_PLANNER_MODEL
    planner_max_steps: int = 8
    voice_name: str = "Fola"
    thinking_level: str = "low"
    fps: float = 1.0
    max_frame_width: int = 1280
    jpeg_quality: int = 75
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000
    audio_chunk_ms: int = 40
    dry_run: bool = False
    confirm_sensitive: bool = True
    full_access: bool = False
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
        thinking_level: str | None = None,
        voice_name: str | None = None,
        fps: float | None = None,
        dry_run: bool | None = False,
        confirm_sensitive: bool | None = True,
        full_access: bool | None = False,
        hands_free: bool | None = False,
        two_brain: bool | None = False,
        vad_rms_threshold: float | None = 800.0,
        mute_sfx: bool | None = False,
        prefs: dict | None = None,
        use_keychain: bool = False,
    ) -> "Settings":
        p = prefs or {}
        keychain_key = ""
        deepseek_kc_key = ""
        if use_keychain:
            from .keystore import DEEPSEEK_KEYCHAIN_ACCOUNT, load_keychain_api_key

            keychain_key = load_keychain_api_key() or ""
            deepseek_kc_key = load_keychain_api_key(account=DEEPSEEK_KEYCHAIN_ACCOUNT) or ""
        env_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
        api_key = keychain_key or env_key
        deepseek_api_key = deepseek_kc_key or os.getenv("DEEPSEEK_API_KEY") or ""
        deepseek_base_url = os.getenv("DEEPSEEK_BASE_URL") or DEFAULT_DEEPSEEK_BASE_URL

        resolved_model = (
            model
            or (str(p["model"]) if p.get("model") else None)
            or os.getenv("GEMINI_LIVE_MODEL")
            or DEFAULT_LIVE_MODEL
        )
        resolved_planner = (
            planner_model
            or (str(p["planner_model"]) if p.get("planner_model") else None)
            or os.getenv("GEMINI_PLANNER_MODEL")
            or DEFAULT_PLANNER_MODEL
        )
        resolved_thinking = (
            thinking_level
            or (str(p["thinking_level"]) if p.get("thinking_level") else None)
            or os.getenv("GEMINI_THINKING_LEVEL")
            or "low"
        )
        resolved_voice = (
            voice_name
            or (str(p["voice_name"]) if p.get("voice_name") else None)
            or os.getenv("GEMINI_VOICE_NAME")
            or "Fola"
        )
        resolved_fps = (
            fps
            if fps is not None
            else float(p["fps"])
            if p.get("fps") is not None
            else 1.0
        )
        resolved_dry_run = bool(p.get("dry_run", False)) if dry_run is None else bool(dry_run)
        resolved_confirm = (
            bool(p.get("confirm_sensitive", True))
            if confirm_sensitive is None
            else bool(confirm_sensitive)
        )
        resolved_full_access = (
            bool(p.get("full_access", False))
            if full_access is None
            else bool(full_access)
        )
        resolved_hands_free = (
            bool(p.get("hands_free", False)) if hands_free is None else bool(hands_free)
        )
        resolved_two_brain = (
            bool(p.get("two_brain", False)) if two_brain is None else bool(two_brain)
        )
        resolved_vad = (
            float(p.get("vad_rms_threshold", 800.0))
            if vad_rms_threshold is None
            else float(vad_rms_threshold)
        )
        resolved_mute = bool(p.get("mute_sfx", False)) if mute_sfx is None else bool(mute_sfx)
        return cls(
            api_key=api_key,
            deepseek_api_key=deepseek_api_key,
            deepseek_base_url=deepseek_base_url,
            model=resolved_model,
            planner_model=resolved_planner,
            voice_name=resolved_voice,
            thinking_level=resolved_thinking,
            fps=resolved_fps,
            dry_run=resolved_dry_run,
            confirm_sensitive=resolved_confirm,
            full_access=resolved_full_access,
            hands_free=resolved_hands_free,
            two_brain=resolved_two_brain,
            vad_rms_threshold=resolved_vad,
            mute_sfx=resolved_mute,
        )
