"""CLI entrypoint, macOS readiness diagnostics, and visual self-demo for voice-control."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import ctypes.util
from pathlib import Path
import sys
import time

from dotenv import load_dotenv
import sounddevice as sd

from .config import DEFAULT_LIVE_MODEL, DEFAULT_PLANNER_MODEL, Settings, is_deepseek_model
from .deepseek_agent import DeepSeekInteractiveAgent
from .keystore import load_preferences
from .live_agent import VoiceControlAgent
from .onboarding import run_onboarding_window
from .overlay import NullOverlay, OverlayController, run_with_overlay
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

    if settings.api_key:
        print("  ✅ GEMINI_API_KEY: configured")
    else:
        print("  ❌ GEMINI_API_KEY: missing (set in .env or export GEMINI_API_KEY=...)")
        ok_all = False

    try:
        w, h = get_logical_screen_size()
        print(f"  ✅ Display (Quartz): {w:.0f} x {h:.0f} logical pts")
    except Exception as exc:
        print(f"  ❌ Display (Quartz): {exc}")
        ok_all = False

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

    trusted = _check_accessibility_trusted()
    if trusted is True:
        print("  ✅ Accessibility: granted (mouse/keyboard & global hotkeys enabled)")
    elif trusted is False:
        print("  ❌ Accessibility: NOT granted")
        print("     -> Grant permission to your Terminal app in System Settings > Privacy & Security > Accessibility")
        ok_all = False
    else:
        print("  ⚠️  Accessibility: could not determine")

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


def run_visual_demo() -> None:
    """Walk through the floating HUD pill states and on-screen target ring (zero API cost)."""
    print("✨ Running Skydive Lite visual HUD & highlight demo (4s)...")

    def _demo_worker(overlay: OverlayController) -> None:
        overlay.set_status("idle")
        time.sleep(0.7)
        overlay.set_status("listening")
        time.sleep(0.8)
        overlay.set_status("acting", "highlight(500, 500)")
        overlay.show_cue(500, 500, "Skydive Lite Ready!", duration=1.8)
        overlay.show_result("Target locked · ready to play")
        time.sleep(1.0)
        overlay.set_status("speaking")
        time.sleep(0.8)
        overlay.set_status("idle")
        time.sleep(0.4)

    run_with_overlay(_demo_worker)
    print("✅ Visual HUD demo completed cleanly.")


def main() -> None:
    load_dotenv()
    pkg_env = Path(__file__).resolve().parents[2] / ".env"
    if pkg_env.exists():
        load_dotenv(pkg_env)

    parser = argparse.ArgumentParser(
        prog="voice-control",
        description="Cheap Skydive for macOS — voice + live-screen computer-use assistant powered by Gemini Live API.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=f"Brain 1 Gemini Live model ID (default: env GEMINI_LIVE_MODEL or {DEFAULT_LIVE_MODEL}; also supports gemini-live-1, gemini-4-live)",
    )
    parser.add_argument(
        "--thinking-level",
        choices=["minimal", "low", "medium", "high"],
        default=None,
        help="Background reasoning depth for Live Interactions models (default: low; minimal is clamped to low on Duplex 1)",
    )
    parser.add_argument(
        "--voice",
        default=None,
        help="Preset voice name for Live Interactions models (default: Fola)",
    )
    parser.add_argument(
        "--two-brain",
        action="store_true",
        help="Experimental: enable Brain 2 verified planner (execute_task) via --planner-model",
    )
    parser.add_argument(
        "--planner-model",
        default=None,
        help=f"Brain 2 planner model ID when --two-brain is set (default: {DEFAULT_PLANNER_MODEL})",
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
        help="Skip terminal confirmation prompts for sensitive shortcuts/commands",
    )
    parser.add_argument(
        "--full-access",
        action="store_true",
        help="Unrestricted local dev mode: skip confirmation prompts and pre-action target guards (double-Esc kill switch stays active)",
    )
    parser.add_argument(
        "--text-only",
        action="store_true",
        help="Type commands in the terminal instead of using microphone/speaker",
    )
    parser.add_argument(
        "--hands-free",
        action="store_true",
        help="Enable continuous hands-free listening with energy-VAD & speaker echo gate",
    )
    parser.add_argument(
        "--vad-threshold",
        type=float,
        default=800.0,
        help="Hands-free speech RMS threshold (default: 800.0; raise if room is noisy)",
    )
    parser.add_argument(
        "--mute-sfx",
        action="store_true",
        help="Disable procedural listening, action, and stop sounds (keep spoken responses)",
    )
    parser.add_argument(
        "--no-overlay",
        action="store_true",
        help="Disable the floating macOS HUD pill & screen highlight overlay",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run a 4-second visual HUD & highlight overlay self-demo and exit",
    )
    parser.add_argument(
        "--check-permissions",
        action="store_true",
        help="Check API key, Screen Recording, Accessibility, and Audio readiness and exit",
    )
    parser.add_argument(
        "--setup",
        action="store_true",
        help="Open the native macOS Onboarding & Compatibility Settings window before starting",
    )
    parser.add_argument(
        "--no-setup",
        action="store_true",
        help="Skip the Onboarding window even if no API key is configured",
    )
    parser.add_argument(
        "--prompt",
        default=None,
        help="Run a single one-shot MacBook command with DeepSeek (e.g. --model deepseek-v4-pro --prompt 'list my windows')",
    )
    args = parser.parse_args()

    saved_prefs = load_preferences()
    settings = Settings.from_env(
        model=args.model,
        planner_model=args.planner_model,
        thinking_level=args.thinking_level,
        voice_name=args.voice,
        fps=args.fps if "--fps" in sys.argv else None,
        dry_run=True if args.dry_run else None,
        confirm_sensitive=False if (args.no_confirm or args.full_access) else None,
        full_access=True if args.full_access else None,
        hands_free=True if args.hands_free else None,
        two_brain=True if args.two_brain else None,
        vad_rms_threshold=args.vad_threshold if "--vad-threshold" in sys.argv else None,
        mute_sfx=True if args.mute_sfx else None,
        prefs=saved_prefs,
        use_keychain=True,
    )

    if args.check_permissions:
        sys.exit(run_permission_check(settings))

    if args.demo:
        run_visual_demo()
        return

    active_key = settings.deepseek_api_key if is_deepseek_model(settings.model) else settings.api_key
    should_open_setup = args.setup or (
        not active_key and not args.text_only and not args.no_setup and not args.prompt
    )
    if should_open_setup:
        updated = run_onboarding_window(settings)
        if updated is None:
            print("👋 Setup cancelled.")
            return
        settings = updated

    if is_deepseek_model(settings.model):
        ds_agent = DeepSeekInteractiveAgent(settings, overlay=NullOverlay())
        try:
            if args.prompt:
                reply = ds_agent.run_once(args.prompt)
                print(reply)
            else:
                ds_agent.run_repl()
        except KeyboardInterrupt:
            print("\n👋 Stopped.")
        except Exception as exc:
            print(f"\n❌ Error: {exc}", file=sys.stderr)
            sys.exit(1)
        return

    use_overlay = (not args.no_overlay) and (not args.text_only)

    try:
        if use_overlay:
            def _worker(overlay: OverlayController) -> None:
                agent = VoiceControlAgent(settings, text_only=False, overlay=overlay)
                asyncio.run(agent.run())

            run_with_overlay(_worker)
        else:
            agent = VoiceControlAgent(settings, text_only=args.text_only, overlay=NullOverlay())
            asyncio.run(agent.run())
    except KeyboardInterrupt:
        print("\n👋 Stopped.")
    except Exception as exc:
        print(f"\n❌ Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
