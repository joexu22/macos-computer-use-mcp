"""macOS Keychain API key storage, persistent preferences, and model compatibility profiles.

Adapted from Open Voice Cursor's KeyStore.swift and ProviderSetup.swift.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
from typing import Any


KEYCHAIN_SERVICE = "com.macos-computer-use.voice-control"
KEYCHAIN_ACCOUNT = "gemini-api-key"
DEEPSEEK_KEYCHAIN_ACCOUNT = "deepseek-api-key"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_PREFS_PATH = Path.home() / ".config" / "voice-control" / "settings.json"


@dataclass(frozen=True)
class ModelProfile:
    """Declares API transport and feature compatibility for a Gemini Live model."""

    id: str
    name: str
    transport: str  # "interactions" | "bidi"
    thinking_levels: tuple[str, ...]
    supports_voice_picker: bool
    supports_text_only: bool
    supports_open_mic_duplex: bool
    note: str


MODEL_PROFILES: tuple[ModelProfile, ...] = (
    ModelProfile(
        id="gemini-live-duplex-1",
        name="Gemini Live Duplex 1 (Full-Duplex)",
        transport="interactions",
        thinking_levels=("low", "medium", "high"),
        supports_voice_picker=True,
        supports_text_only=False,
        supports_open_mic_duplex=True,
        note="Full-duplex audio+video over Live Interactions. 'minimal' thinking is clamped to 'low'; headphones recommended for open-mic.",
    ),
    ModelProfile(
        id="gemini-live-1",
        name="Gemini Live 1 (Turn-Based)",
        transport="interactions",
        thinking_levels=("minimal", "low", "medium", "high"),
        supports_voice_picker=True,
        supports_text_only=True,
        supports_open_mic_duplex=False,
        note="Live Interactions with VAD/PTT turns. Supports all thinking levels and --text-only.",
    ),
    ModelProfile(
        id="gemini-4-live",
        name="Gemini 4 Live (Bidi Legacy)",
        transport="bidi",
        thinking_levels=(),
        supports_voice_picker=False,
        supports_text_only=True,
        supports_open_mic_duplex=False,
        note="BidiGenerateContent Live API. Thinking level & voice picker are not used on this transport.",
    ),
    ModelProfile(
        id="deepseek-v4-pro",
        name="DeepSeek V4 Pro (Full Mac Agent)",
        transport="deepseek",
        thinking_levels=(),
        supports_voice_picker=False,
        supports_text_only=True,
        supports_open_mic_duplex=False,
        note="Latest DeepSeek V4 Pro via api.deepseek.com with full tool calling (mac_exec, manage_windows, AppleScript, browser, UI). Uses DEEPSEEK_API_KEY.",
    ),
    ModelProfile(
        id="deepseek-flash",
        name="DeepSeek Flash (Fast Mac Agent)",
        transport="deepseek",
        thinking_levels=(),
        supports_voice_picker=False,
        supports_text_only=True,
        supports_open_mic_duplex=False,
        note="Fast DeepSeek Flash via api.deepseek.com with full tool calling over your MacBook. Uses DEEPSEEK_API_KEY.",
    ),
)

VOICE_CHOICES: tuple[str, ...] = ("Fola", "Puck", "Charon", "Kore", "Fenrir", "Aoede")
ALL_THINKING_LEVELS: tuple[str, ...] = ("minimal", "low", "medium", "high")


def get_model_profile(model_id: str) -> ModelProfile:
    """Return the matching ModelProfile, or a safe inferred profile for custom model IDs."""
    norm = (model_id or "").strip().lower().removeprefix("models/")
    for prof in MODEL_PROFILES:
        if prof.id == norm:
            return prof
    if "duplex" in norm:
        return ModelProfile(
            id=model_id.strip(),
            name=model_id.strip(),
            transport="interactions",
            thinking_levels=("low", "medium", "high"),
            supports_voice_picker=True,
            supports_text_only=False,
            supports_open_mic_duplex=True,
            note="Custom duplex model (Live Interactions API).",
        )
    if norm.startswith("deepseek"):
        return ModelProfile(
            id=model_id.strip(),
            name=model_id.strip(),
            transport="deepseek",
            thinking_levels=(),
            supports_voice_picker=False,
            supports_text_only=True,
            supports_open_mic_duplex=False,
            note="Custom DeepSeek model via api.deepseek.com. Uses DEEPSEEK_API_KEY.",
        )
    if norm.startswith("gemini-live-"):
        return ModelProfile(
            id=model_id.strip(),
            name=model_id.strip(),
            transport="interactions",
            thinking_levels=("minimal", "low", "medium", "high"),
            supports_voice_picker=True,
            supports_text_only=True,
            supports_open_mic_duplex=False,
            note="Custom Live Interactions model.",
        )
    return ModelProfile(
        id=model_id.strip() or "gemini-4-live",
        name=model_id.strip() or "gemini-4-live",
        transport="bidi",
        thinking_levels=(),
        supports_voice_picker=False,
        supports_text_only=True,
        supports_open_mic_duplex=False,
        note="Custom Bidi Live model.",
    )


def clamp_thinking_level(model_id: str, thinking_level: str) -> str:
    """Ensure thinking_level is valid for `model_id` (falling back to the first supported level)."""
    prof = get_model_profile(model_id)
    lvl = (thinking_level or "low").strip().lower()
    if not prof.thinking_levels:
        return lvl
    if lvl in prof.thinking_levels:
        return lvl
    return prof.thinking_levels[0]


# ---------------------------------------------------------------------------
# macOS Login Keychain (via /usr/bin/security — zero extra dependencies)
# ---------------------------------------------------------------------------

def load_keychain_api_key(
    *, service: str = KEYCHAIN_SERVICE, account: str = KEYCHAIN_ACCOUNT
) -> str | None:
    """Read the saved Gemini API key from the macOS login Keychain, or None if not stored."""
    try:
        proc = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode == 0:
            key = proc.stdout.strip()
            return key if key else None
    except Exception:
        pass
    return None


def save_keychain_api_key(
    api_key: str,
    *,
    service: str = KEYCHAIN_SERVICE,
    account: str = KEYCHAIN_ACCOUNT,
) -> bool:
    """Store or replace the Gemini API key in the macOS login Keychain. Never logs the key."""
    cleaned = api_key.strip()
    if not cleaned:
        return False
    try:
        proc = subprocess.run(
            [
                "/usr/bin/security",
                "add-generic-password",
                "-U",
                "-s",
                service,
                "-a",
                account,
                "-l",
                "Voice Control Gemini API Key",
                "-w",
                cleaned,
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.returncode == 0
    except Exception:
        return False


def delete_keychain_api_key(
    *, service: str = KEYCHAIN_SERVICE, account: str = KEYCHAIN_ACCOUNT
) -> bool:
    """Remove the saved Gemini API key from the macOS login Keychain ('Forget Key')."""
    try:
        proc = subprocess.run(
            ["/usr/bin/security", "delete-generic-password", "-s", service, "-a", account],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return proc.returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Non-secret persistent preferences (~/.config/voice-control/settings.json)
# ---------------------------------------------------------------------------

_ALLOWED_PREF_KEYS: frozenset[str] = frozenset({
    "model",
    "planner_model",
    "thinking_level",
    "voice_name",
    "fps",
    "dry_run",
    "confirm_sensitive",
    "full_access",
    "hands_free",
    "two_brain",
    "mute_sfx",
    "vad_rms_threshold",
})


def load_preferences(path: Path = DEFAULT_PREFS_PATH) -> dict[str, Any]:
    """Load saved non-secret preferences from disk (returns {} if absent or unreadable)."""
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if k in _ALLOWED_PREF_KEYS}
    except Exception:
        return {}


def save_preferences(prefs: dict[str, Any], path: Path = DEFAULT_PREFS_PATH) -> bool:
    """Persist non-secret preferences to disk (API keys are explicitly stripped)."""
    filtered = {k: v for k, v in prefs.items() if k in _ALLOWED_PREF_KEYS}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(filtered, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Lightweight API key check (never sends screen content)
# ---------------------------------------------------------------------------

def verify_gemini_api_key(api_key: str) -> tuple[bool, str]:
    """Validate a Gemini API key via a lightweight metadata request (never sends screen data)."""
    cleaned = (api_key or "").strip()
    if not cleaned:
        return False, "Paste a Gemini API key or set GEMINI_API_KEY in your environment."
    try:
        from google import genai

        client = genai.Client(api_key=cleaned, http_options={"api_version": "v1beta"})
        # Fetch at most 1 model entry — fast, free, proves key auth works.
        pager = client.models.list(config={"page_size": 1})
        _ = next(iter(pager), None)
        return True, "API key verified."
    except Exception as exc:
        msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        if "API_KEY_INVALID" in msg or "400" in msg or "401" in msg or "403" in msg:
            return False, "API key was rejected by Gemini. Check the key and try again."
        return False, f"Could not verify key: {msg[:120]}"


def verify_deepseek_api_key(
    api_key: str, *, base_url: str = DEFAULT_DEEPSEEK_BASE_URL
) -> tuple[bool, str]:
    """Validate a DeepSeek API key via GET /models (free metadata request, zero screen data)."""
    import urllib.error
    import urllib.request

    cleaned = (api_key or "").strip()
    if not cleaned:
        return False, "Paste a DeepSeek API key or set DEEPSEEK_API_KEY in your environment."
    url = base_url.rstrip("/") + "/models"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {cleaned}",
            "Accept": "application/json",
            "User-Agent": "voice-control/0.1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        models = [m.get("id", "") for m in data.get("data", []) if isinstance(m, dict)]
        if models:
            return True, f"DeepSeek key verified ({', '.join(models[:4])})."
        return True, "DeepSeek API key verified."
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return False, "API key was rejected by DeepSeek. Check the key and try again."
        return False, f"DeepSeek API error (HTTP {exc.code})."
    except Exception as exc:
        return False, f"Could not verify DeepSeek key: {str(exc)[:120]}"
