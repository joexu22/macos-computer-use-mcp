"""CLI entrypoint and macOS permission diagnostics for voice-control."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import ctypes.util
from pathlib import Path
import sys

from dotenv import load_dotenv
import sounddevice as sd

from .config import DEFAULT_LIVE_MODEL, Settings
from .live_agent import VoiceControlAgent
from .screen import capture_screen, get_logical_screen_size


def _check_accessibility_trusted() -> bool | None:
    try:
        path = ctypes.util.find_library("ApplicationServices")
        if not path:
            return None
        lib = ctypes.cdll.LoadLibrary(path)
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(lib.AXIsProcessTrusted())
    except Exception:
        return None


def run_permission_check(settings: Settings) -> int:
    print("🔍 voice-control macOS readiness check\n")
    ok_all = True

    # 1. API Key
    if settings.api_key:
        print("  ✅ GEMINI_API_KEY: configured")
    else:
        print("  ❌ GEMINI_API_KEY: missing (set in .env or export GEMINI_API_KEY=...)")
        ok_all = False

    # 2. Display / Quartz
    try:
        w, h = get_logical_screen_size()
        print(f"  ✅ Display (Quartz): {w:.0f} x {h:.0f} logical pts")
    except Exception as exc:
        print(f"  ❌ Display (Quartz): {exc}")
        ok_all = False

    # 3. Screen Recording
    try:
        frame = capture_screen(max_width=640, jpeg_quality=60)
        print(
            f"  ✅ Screen Recording: captured {frame.encoded_width}x{frame.encoded_height} "
            f"({len(frame.jpeg_bytes) // 1024} KB JPEG)"
        )
    except Exception as exc:
        print(f"  ❌ Screen Recording: {exc}")
        print("     -> Grant permission in System Settings > Privacy & Security > Screen Recording")
        ok_all = False

    # 4. Accessibility
    trusted = _check_accessibility_trusted()
    if trusted is True:
        print("  ✅ Accessibility: granted (mouse/keyboard & global hotkeys enabled)")
    elif trusted is False:
        print("  ❌ Accessibility: NOT granted")
        print("     -> Grant permission to your Terminal app in System Settings > Privacy & Security > Accessibility")
        ok_all = False
    else:
        print("  ⚠️  Accessibility: could not determine")

    # 5. Audio devices
    try:
        in_dev = sd.query_devices(kind="input")
        out_dev = sd.query_devices(kind="output")
        print(f"  ✅ Microphone: {in_dev['name']}")
        print(f"  ✅ Speaker:    {out_dev['name']}")
    except Exception as exc:
        print(f"  ❌ Audio I/O: {exc}")
        ok_all = False

    print()
    return 0 if ok_all else 1


def main() -> None:
    # Load .env from current working directory and package parent directory if present
    load_dotenv()
    pkg_env = Path(__file__).resolve().parents[2] / ".env"
    if pkg_env.exists():
        load_dotenv(pkg_env)

    parser = argparse.ArgumentParser(
        prog="voice-control",
        description="Skydive-inspired macOS voice + computer-use assistant powered by Gemini Live API.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=f"Gemini Live model ID (default: env GEMINI_LIVE_MODEL or {DEFAULT_LIVE_MODEL})",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=1.0,
        help="Active screen capture frame rate (default: 1.0)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log every computer-use action without actually moving the mouse or typing",
    )
    parser.add_argument(
        "--no-confirm",
        action="store_true",
        help="Skip terminal confirmation prompts for sensitive shortcuts (not recommended)",
    )
    parser.add_argument(
        "--text-only",
        action="store_true",
        help="Type commands in the terminal instead of using microphone/speaker",
    )
    parser.add_argument(
        "--check-permissions",
        action="store_true",
        help="Check API key, Screen Recording, Accessibility, and Audio readiness and exit",
    )
    args = parser.parse_args()

    settings = Settings.from_env(
        model=args.model,
        fps=args.fps,
        dry_run=args.dry_run,
        confirm_sensitive=not args.no_confirm,
    )

    if args.check_permissions:
        sys.exit(run_permission_check(settings))

    agent = VoiceControlAgent(settings, text_only=args.text_only)
    try:
        asyncio.run(agent.run())
    except KeyboardInterrupt:
        print("\n👋 Stopped.")
    except Exception as exc:
        print(f"\n❌ Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
