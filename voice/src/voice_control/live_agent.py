"""Gemini Live API real-time voice + screen + computer-use session with auto-reconnect & HUD."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import re
import time
from typing import Any, Callable

from google import genai
from google.genai import types

from .actions import MacController, SafetyController
from .audio import AudioIO
from .config import Settings, is_deepseek_model, is_duplex_model, is_live_interactions_model
from .deepseek_agent import DeepSeekExecutor
from .hotkeys import HotkeyManager
from .ledger import ActionLedger, ActionState
from .observation import ObservationStore, QuickGuard, frontmost_app_info
from .overlay import NullOverlay, OverlayController
from .planner import PrecisionPlanner
from .screen import capture_screen
from .sfx import sfx_action_fail, sfx_action_hit, sfx_kill_switch, sfx_listen_send, sfx_listen_start
from .tools import build_computer_use_tools, build_interactions_tools, dispatch_tool_call


SYSTEM_INSTRUCTION = """You are a fast, voice-first macOS desktop & terminal control assistant (Cheap Skydive for macOS).
Treat the Mac like a responsive game world: precise targets, immediate actions, and crisp feedback.
You receive live voice commands and live screenshots of the user's primary macOS display.
Take action directly using your tools whenever the user asks you to do something — and NEVER claim you completed an action unless the tool actually returned success.

Rules:
1. Every screenshot has yellow numbered Set-of-Mark badges [1..40] on clickable buttons/links/fields, PLUS a cyan 0..1000 coordinate grid (100..900) and a pink crosshair at the live cursor.
   - ALWAYS prefer `click_element(id)` and `type_into_element(id, text)` whenever the target has a yellow badge number!
   - Fall back to `click(x, y)` on the cyan grid only for unlabeled canvases/images.
   - NEVER run `screencapture` or PIL pixel-sampling scripts via `run_shell_command`.
2. Full MacBook, browser, window & terminal control:
   - You have COMPLETE local control over this MacBook. NEVER say "I don't have a tool for that" when you can accomplish it with `manage_windows`, `mac_exec`, `run_applescript`, `run_shell_command`, `browser_*`, or UI actions.
   - For minimizing/hiding/tiling/maximizing windows, call `manage_windows(action=...)` directly (`minimize_all`, `hide_others`, `show_desktop`, `minimize`, `maximize`, `tile_left`, `tile_right`, `center`).
   - For Safari or Chrome navigation/tabs, prefer `browser_navigate`, `browser_list_tabs`, and `browser_switch_tab` over clicking tiny browser toolbars.
   - For arbitrary scripts, file ops, system settings, clipboard, or automation, use `mac_exec` (`shell`, `python`, `applescript`, `jxa`, `clipboard_read`, `clipboard_write`) or `run_applescript`.
   - NEVER type into the `voice-control` log terminal window itself.
   - Use `run_shell_command` / `mac_exec` (background) or `run_in_terminal` (visible Terminal) for shell commands.
   - Use `open_app` for apps, `type_and_submit` for OTHER focused apps/CLIs, and `highlight(x, y, label)` to point something out on screen.
3. Chain-of-progress & double-check discipline:
   - NEVER narrate "I'm opening it... almost there... it's open!" before actually calling the tool! Call the tool FIRST, then read the returned `result` and `verification` state (`active_app`, `visible_windows`).
   - ALWAYS double-check `verification`: if a tool returns `PARTIAL:`, `Failed`, `Refused`, or the expected window/change didn't happen, DO NOT claim success — change approach and call another tool (e.g. `run_applescript`, `mac_exec`, `manage_windows`, `list_windows`) until the goal is genuinely verified!
   - Use snappy 3–8 word spoken callouts, with no rambling or filler commentary.
   - Chain follow-up actions within the user's request without asking at every tiny step; stop on ambiguity or interruption.
4. Never delete important files or run destructive shell commands without user intent.
"""

TWO_BRAIN_SYSTEM_INSTRUCTION = """You are Brain 1: the fast, voice-first front-end for Cheap Skydive on macOS.
You have FULL local MacBook & terminal development control — directly via tools AND via Brain 2 (`execute_task(goal)` powered by DeepSeek V4 Pro, which runs a full chain-of-thought + double-check + strategy-pivot loop).

CRITICAL HONESTY, DOUBLE-CHECK & CHAIN-OF-PROGRESS RULES:
1. NEVER narrate "launching... almost there... it's done!" without calling a tool FIRST! Call a tool immediately, then inspect its returned `result` and `verification` (`active_app`, `visible_windows`).
2. NEVER claim you completed a task unless the tool result + `verification` ACTUALLY prove it! If a tool returns `PARTIAL:`, `Failed`, or didn't achieve the full goal (e.g., windows still visible, app didn't open a window), IMMEDIATELY change strategy and call another tool (or `execute_task`) until it is verified complete.
3. For ANY multi-step task, terminal development, coding, debugging, file editing, or multi-window workflow, call `execute_task(goal)` so DeepSeek V4 Pro plans, executes, double-checks, and verifies the entire chain of progress.
4. For instant 1-step actions (`manage_windows`, `open_app`, `open_url`, `click`, `click_element`, `type_and_submit`, `mac_exec`, `run_shell_command`, `run_applescript`, `highlight`), call the tool directly and verify its `verification` output before reporting done.
5. Keep spoken callouts crisp (3–8 words). No rambling or filler chatter.
"""


def _short_tool_label(name: str, args: dict) -> str:
    if name == "execute_task":
        g = str(args.get("goal", ""))
        return f"Brain2: {g[:28]}"
    if name == "click_element":
        return f"click [#{args.get('element_id')}]"
    if name == "type_into_element":
        return f"type [#{args.get('element_id')}]"
    if name in ("browser_navigate", "browser_switch_tab"):
        val = args.get("url") or args.get("query") or ""
        return f"{name}({str(val)[:26]})"
    if name in ("open_app", "open_url"):
        val = args.get("app_name") or args.get("url") or ""
        return f"{name}({val})"
    if name == "manage_windows":
        app = args.get("app_name")
        return f"win:{args.get('action')}" + (f"({app})" if app else "")
    if name == "run_applescript":
        return "applescript"
    if name == "mac_exec":
        return f"{args.get('mode', 'shell')}: {str(args.get('command', ''))[:24]}"
    if name in ("run_shell_command", "run_in_terminal"):
        return f"$ {args.get('command', '')}"
    if name == "click":
        return f"click({args.get('x')}, {args.get('y')})"
    if name == "highlight":
        return f"highlight({args.get('label') or ''})"
    if name == "type_and_submit":
        return f"type({args.get('text', '')[:24]})"
    return name


def _tool_outcome(name: str, result: dict) -> str:
    """Interpret existing string tool results without changing the tool API."""
    if "error" in result:
        return "failed"
    message = str(result.get("result", "")).strip()
    if name in ("click_element", "type_into_element"):
        message = re.sub(r"^Element #\d+ \(.*\): ", "", message, count=1)
    if message.startswith("[DRY RUN]"):
        return "preview"
    if name in ("run_shell_command", "mac_exec") and message.startswith("Exit "):
        return "success" if message.startswith("Exit 0:") else "failed"
    if name == "execute_task":
        return "success" if message.startswith("Verified done:") else "failed"
    if not message or re.match(
        r"^(Refused:|PARTIAL:|Failed\b|Could not\b|Unknown (key|modifier|tool):|"
        r"User declined\b|Action aborted:|Action cancelled:|Action skipped:|Aborted:|"
        r"Observation #\d+ expired\b|No observation captured\b|"
        r".* interrupted by kill switch\.|"
        r"Element #\d+ not found\b|No (Safari|Chrome) tab matched:|"
        r"(Command|Query|App name) cannot be empty\.|Command timed out\b|"
        r"Accessibility inspection error:|No frontmost application)", message
    ):
        return "failed"
    return "success"


class VoiceControlAgent:
    """Connects mic, speaker, screen frames, hotkeys, HUD overlay, and macOS actions to Gemini Live."""

    def __init__(
        self,
        settings: Settings,
        *,
        text_only: bool = False,
        overlay: OverlayController | None = None,
    ) -> None:
        self.settings = settings
        self.text_only = text_only
        self.persistent_mode = settings.hands_free
        self._use_interactions = is_live_interactions_model(settings.model)
        self._is_duplex = is_duplex_model(settings.model)
        self.overlay: OverlayController = overlay if overlay is not None else NullOverlay()
        self.safety = SafetyController(
            dry_run=settings.dry_run,
            confirm_sensitive=settings.confirm_sensitive,
            full_access=settings.full_access,
        )
        self.observations = ObservationStore()
        self.guard = QuickGuard()
        self.ledger = ActionLedger()
        self._last_sent_observation_id: int | None = None
        self.controller = MacController(
            self.safety,
            on_visual_cue=self.overlay.show_cue,
            observation_store=self.observations,
            guard=self.guard,
        )
        self.planner: PrecisionPlanner | DeepSeekExecutor | None = None
        if settings.two_brain:
            progress_cb = lambda step, total, detail: self.overlay.set_status(
                "acting", f"Brain2 [{step}/{total}] {detail}"
            )
            if is_deepseek_model(settings.planner_model) and settings.deepseek_api_key:
                self.planner = DeepSeekExecutor(
                    api_key=settings.deepseek_api_key,
                    controller=self.controller,
                    model=settings.planner_model,
                    base_url=settings.deepseek_base_url,
                    max_steps=settings.planner_max_steps,
                    on_progress=progress_cb,
                )
            elif settings.api_key:
                self.planner = PrecisionPlanner(
                    api_key=settings.api_key,
                    controller=self.controller,
                    model=settings.planner_model,
                    max_steps=settings.planner_max_steps,
                    on_progress=progress_cb,
                )
        self._active_until = 0.0
        self._in_tool_call = False
        self._stop_event = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None

    def request_stop(self) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._stop_event.set)
        else:
            self._stop_event.set()

    def _play_sfx(self, audio: AudioIO | None, cue: Callable[[], bytes]) -> None:
        if audio is not None and not self.text_only and not self.settings.mute_sfx:
            audio.enqueue_output(cue(), sfx=True)

    def _show_tool_result(self, name: str, result: dict, audio: AudioIO | None) -> None:
        # An in-flight result must not overwrite the stopped HUD or power-down cue.
        if self.safety.interrupted:
            return
        outcome = _tool_outcome(name, result)
        detail = str(result.get("error", result.get("result", "No result")))
        self.overlay.show_result(detail, outcome)
        if outcome != "preview":
            self._play_sfx(audio, sfx_action_hit if outcome == "success" else sfx_action_fail)

    def _mark_active(self, seconds: float = 15.0) -> None:
        self._active_until = max(self._active_until, time.monotonic() + seconds)

    async def _send_screen_frame(self, session) -> None:
        try:
            frame = await asyncio.to_thread(
                capture_screen,
                self.settings.max_frame_width,
                self.settings.jpeg_quality,
                observation_store=self.observations,
            )
            self._last_sent_observation_id = frame.frame_id
            await session.send_realtime_input(
                video=types.Blob(data=frame.jpeg_bytes, mime_type="image/jpeg")
            )
        except Exception as exc:
            print(f"[screen] capture error: {exc}", flush=True)

    async def _send_interactions_screen_frame(self, session) -> None:
        try:
            frame = await asyncio.to_thread(
                capture_screen,
                self.settings.max_frame_width,
                self.settings.jpeg_quality,
                observation_store=self.observations,
            )
            self._last_sent_observation_id = frame.frame_id
            await session.send(
                {
                    "event_type": "input.video.append",
                    "mime_type": "image/jpeg",
                    "data": base64.b64encode(frame.jpeg_bytes).decode("ascii"),
                }
            )
        except Exception as exc:
            print(f"[screen] capture error: {exc}", flush=True)

    async def _execute_tool_call(
        self,
        call_id: str,
        name: str,
        args: dict[str, Any],
        *,
        epoch: int,
        observation_id: int | None,
        prior_failed: bool = False,
    ) -> tuple[dict[str, Any], str]:
        """Execute one tool call with deduplication, epoch gating, and ledger tracking."""
        existing = self.ledger.already_executed(call_id)
        if existing is not None:
            result = {"result": f"Skipped duplicate call {call_id} ({name} already executed)."}
            return result, "success"

        rec = self.ledger.queue(
            name, call_id=call_id, epoch=epoch, observation_id=observation_id
        )

        if self.safety.interrupted:
            self.ledger.settle(rec.id, ActionState.CANCELLED, reason="kill_switch")
            return {"error": "Action aborted: kill switch is active."}, "failed"
        if not self.safety.gate.is_current(epoch):
            self.ledger.settle(rec.id, ActionState.CANCELLED, reason="superseded")
            return {"error": "Action cancelled: superseded by a newer turn."}, "failed"
        if prior_failed:
            self.ledger.settle(rec.id, ActionState.CANCELLED, reason="prior_failed")
            return {
                "error": "Action skipped: an earlier action in this batch failed or was refused."
            }, "failed"

        result = await asyncio.to_thread(
            dispatch_tool_call,
            self.controller,
            name,
            args,
            planner=self.planner,
            epoch=epoch,
            observation_id=observation_id,
        )
        outcome = _tool_outcome(name, result)
        if (
            outcome != "preview"
            and name
            in (
                "click",
                "click_element",
                "type_into_element",
                "type_and_submit",
                "press_key",
                "drag",
                "open_app",
                "open_url",
                "manage_windows",
                "run_applescript",
                "run_in_terminal",
                "browser_navigate",
                "browser_switch_tab",
            )
            and not self.safety.interrupted
        ):
            try:
                _, active_app, _ = frontmost_app_info()
                wins_raw = await asyncio.to_thread(self.controller.list_windows)
                wins_list = (
                    []
                    if wins_raw == "No visible windows found."
                    else [ln.lstrip("- ").strip() for ln in wins_raw.splitlines()[:6]]
                )
                result = dict(result)
                result["verification"] = {
                    "active_app": active_app or "(unknown)",
                    "visible_windows_count": len(wins_list),
                    "visible_windows": wins_list,
                }
            except Exception:
                pass
        if outcome == "preview":
            self.ledger.settle(rec.id, ActionState.DRY_RUN)
        elif outcome == "success":
            msg = str(result.get("result", ""))
            verified = (
                (name == "execute_task" and msg.startswith("Verified done:"))
                or (name == "run_shell_command" and msg.startswith("Exit 0:"))
            )
            self.ledger.settle(
                rec.id, ActionState.VERIFIED if verified else ActionState.SENT
            )
        else:
            err_txt = str(result.get("error", result.get("result", "")))
            cancelled = "interrupted" in err_txt.lower() or "cancelled" in err_txt.lower() or "aborted" in err_txt.lower()
            self.ledger.settle(
                rec.id,
                ActionState.CANCELLED if cancelled else ActionState.REFUSED,
                reason=err_txt[:120],
            )
        return result, outcome

    def _build_interactions_create_kwargs(self, sys_inst: str) -> dict[str, Any]:
        thinking = (self.settings.thinking_level or "low").strip().lower()
        if self._is_duplex and thinking == "minimal":
            thinking = "low"
        audio_cfg: dict[str, Any] = {
            "input_stream": f"audio/pcm;rate={self.settings.input_sample_rate}",
        }
        if not self._is_duplex:
            audio_cfg["vad_mode"] = "auto"
        gen_cfg: dict[str, Any] = {
            "thinking_level": thinking,
            "audio_config": audio_cfg,
        }
        if self.settings.voice_name:
            gen_cfg["speech_config"] = [
                {"voice": self.settings.voice_name, "language": "en-US"}
            ]
        return {
            "model": self.settings.model,
            "store": False,
            "system_instruction": sys_inst,
            "tools": build_interactions_tools(include_planner=self.settings.two_brain),
            "generation_config": gen_cfg,
            "api_version": "v1beta",
        }

    async def run(self) -> None:
        if not self.settings.api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Add it to voice/.env or export GEMINI_API_KEY."
            )
        if self.text_only and self._is_duplex:
            raise RuntimeError(
                f"{self.settings.model} is a full-duplex audio+video model and does not support "
                "--text-only. Use --model gemini-live-1 or --model gemini-4-live for --text-only."
            )

        loop = asyncio.get_running_loop()
        self._loop = loop
        client = genai.Client(
            api_key=self.settings.api_key,
            http_options={"api_version": "v1beta"},
        )

        modalities = ["TEXT"] if self.text_only else ["AUDIO"]
        sys_inst = TWO_BRAIN_SYSTEM_INSTRUCTION if self.settings.two_brain else SYSTEM_INSTRUCTION
        if self._is_duplex:
            sys_inst = (
                sys_inst
                + "\n5. Full-duplex mode: STAY SILENT when the session connects until the user speaks first. "
                "Listen continuously, yield naturally when interrupted, NEVER narrate fake progress without "
                "calling a tool, and ALWAYS double-check each tool's `verification` state before claiming done.\n"
            )
        live_config = types.LiveConnectConfig(
            response_modalities=modalities,
            system_instruction=sys_inst,
            tools=[build_computer_use_tools(include_planner=self.settings.two_brain)],
        )

        audio: AudioIO | None = None
        hotkeys: HotkeyManager | None = None
        ptt_events: asyncio.Queue[str] = asyncio.Queue()

        def on_turn_start() -> None:
            if self.safety.interrupted:
                return
            self.safety.advance_turn()
            self._mark_active(20.0)
            self.overlay.set_status("listening")
            self._play_sfx(audio, sfx_listen_start)
            loop.call_soon_threadsafe(ptt_events.put_nowait, "start")

        def on_turn_end() -> None:
            if self.safety.interrupted:
                return
            self._mark_active(15.0)
            self.overlay.set_status("acting", "thinking...")
            self._play_sfx(audio, sfx_listen_send)
            loop.call_soon_threadsafe(ptt_events.put_nowait, "end")

        if not self.text_only:
            audio = AudioIO(
                loop,
                input_rate=self.settings.input_sample_rate,
                output_rate=self.settings.output_sample_rate,
                chunk_ms=self.settings.audio_chunk_ms,
                hands_free=self.settings.hands_free and not self._is_duplex,
                continuous_mic=self.settings.hands_free and self._is_duplex,
                vad_rms_threshold=self.settings.vad_rms_threshold,
                vad_silence_ms=self.settings.vad_silence_ms,
                on_speech_start=on_turn_start,
                on_speech_end=on_turn_end,
            )
            audio.start()

        def on_ptt_start() -> None:
            self.safety.reset_kill_switch()
            if audio is not None:
                audio.clear_output()
                if self._is_duplex:
                    audio.set_continuous_mic(self.persistent_mode)
                else:
                    audio.set_vad_enabled(self.persistent_mode)
                audio.set_recording(True)
            on_turn_start()

        def on_ptt_end() -> None:
            if audio is not None:
                audio.set_recording(False)
            on_turn_end()

        def on_toggle_persistent() -> None:
            self.persistent_mode = not self.persistent_mode
            if self.persistent_mode:
                self.safety.reset_kill_switch()
            if audio is not None:
                # Space upgrades the PTT chord: cancel recording without an end turn.
                audio.set_recording(False)
                if self._is_duplex:
                    audio.set_continuous_mic(self.persistent_mode)
                    audio.set_vad_enabled(False)
                else:
                    audio.set_vad_enabled(self.persistent_mode)
            self.overlay.set_status("hands_free_idle" if self.persistent_mode else "idle")
            if self._is_duplex:
                label = "Full-Duplex Open Mic ON" if self.persistent_mode else "Full-Duplex Open Mic OFF (PTT)"
            else:
                label = "Persistent ON" if self.persistent_mode else "Persistent OFF"
            self.overlay.show_result(label)
            self._play_sfx(audio, sfx_listen_start if self.persistent_mode else sfx_listen_send)
            print(f"\n🎙️  {label} (⌃⌥⌘ Space)", flush=True)

        def on_kill_switch() -> None:
            self.safety.trigger_kill_switch()
            self.persistent_mode = False
            self.overlay.set_status("stopped")
            if audio is not None:
                audio.set_recording(False)
                audio.set_continuous_mic(False)
                audio.set_vad_enabled(False)
                audio.clear_output()
                self._play_sfx(audio, sfx_kill_switch)
            print("\n🛑 KILL SWITCH ACTIVATED (double-Esc). Persistent OFF. Hold ⌃⌥⌘ to talk; ⌃⌥⌘ Space to resume persistent.", flush=True)

        def on_quit() -> None:
            self.safety.trigger_kill_switch()
            self.persistent_mode = False
            if audio is not None:
                audio.set_recording(False)
                audio.set_continuous_mic(False)
                audio.set_vad_enabled(False)
                audio.clear_output()
            print("\n👋 Exiting voice-control cleanly...", flush=True)
            self.request_stop()
            self.overlay.stop()

        self.overlay.register_actions(
            on_toggle_persistent=on_toggle_persistent,
            on_kill_switch=on_kill_switch,
            on_quit=on_quit,
        )

        hotkeys = HotkeyManager(
            on_ptt_start=on_ptt_start,
            on_ptt_end=on_ptt_end,
            on_kill_switch=on_kill_switch,
            on_toggle_persistent=on_toggle_persistent,
            on_quit=on_quit,
            double_esc_window_s=self.settings.double_esc_window_s,
        )
        hotkeys.start()

        print("\033]0;voice-control (background)\007", end="", flush=True)
        if self.text_only:
            mode_label = "TEXT-ONLY"
        elif self._is_duplex and self.settings.hands_free:
            mode_label = "FULL-DUPLEX OPEN MIC (headphones recommended; ⌃⌥⌘ Space to toggle)"
        elif self._is_duplex:
            mode_label = "FULL-DUPLEX PTT (hold ⌃⌥⌘ to talk; ⌃⌥⌘ Space for open-mic duplex)"
        elif self.settings.hands_free:
            mode_label = f"HANDS-FREE VAD (threshold={self.settings.vad_rms_threshold:.0f}, ⌃⌥⌘ override)"
        else:
            mode_label = "VOICE (hold Control+Option+Command to talk)"
        dry_label = " [DRY-RUN]" if self.settings.dry_run else ""
        api_label = "Live Interactions API" if self._use_interactions else "BidiGenerateContent Live API"
        brain_info = (
            f"Brain1={self.settings.model} + Brain2={self.settings.planner_model}"
            if self.settings.two_brain
            else f"model={self.settings.model}"
        )
        print(f"🎙️  voice-control connected ({api_label}) -> {brain_info} | {mode_label}{dry_label}")
        print("⌃⌥⌘ Space = persistent ON/OFF (continuous hands-free listening).")
        print("🛑 Double-tap Esc = instant stop · 🚪 Exit anytime: ⌃⌥⌘ Q, Menu bar 🎙️ → Quit, or Ctrl+C.\n", flush=True)

        try:
            if self._use_interactions:
                await self._run_interactions_loop(client, sys_inst, audio, ptt_events)
            else:
                await self._run_bidi_loop(client, live_config, audio, ptt_events)
        finally:
            self.overlay.set_status("idle")
            if hotkeys is not None:
                hotkeys.stop()
            if audio is not None:
                audio.stop()

    async def _run_bidi_loop(
        self,
        client: genai.Client,
        live_config: types.LiveConnectConfig,
        audio: AudioIO | None,
        ptt_events: asyncio.Queue[str],
    ) -> None:
        attempt = 0
        while not self._stop_event.is_set() and not self.overlay._stop_requested.is_set():
            try:
                async with client.aio.live.connect(
                    model=self.settings.model, config=live_config
                ) as session:
                    attempt = 0
                    self.overlay.set_status(
                        "stopped" if self.safety.interrupted else
                        "hands_free_idle" if self.persistent_mode else "idle"
                    )
                    self._mark_active(20.0)
                    await self._send_screen_frame(session)
                    await asyncio.sleep(0.15)

                    tasks = [
                        asyncio.create_task(self._receive_loop(session, audio), name="receive"),
                        asyncio.create_task(self._screen_loop(session), name="screen"),
                        asyncio.create_task(self._watch_stop(), name="stop_watcher"),
                    ]
                    if self.text_only:
                        tasks.append(
                            asyncio.create_task(self._text_input_loop(session), name="text_in")
                        )
                    else:
                        assert audio is not None
                        tasks.append(
                            asyncio.create_task(
                                self._audio_send_loop(session, audio, ptt_events),
                                name="audio_send",
                            )
                        )

                    done, pending = await asyncio.wait(
                        tasks, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)

                    for task in done:
                        exc = task.exception()
                        if exc is not None and not isinstance(exc, asyncio.CancelledError):
                            raise exc

                    if self._stop_event.is_set() or self.overlay._stop_requested.is_set():
                        break

                    # Clean server-side session close (e.g. 10-min limit) -> reconnect seamlessly
                    attempt += 1
                    delay = min(8.0, 1.5 * attempt)
                    self.overlay.set_status("reconnecting")
                    print(f"\n🔄 Session ended; reconnecting in {delay:.1f}s...", flush=True)
                    await asyncio.sleep(delay)

            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._stop_event.is_set() or self.overlay._stop_requested.is_set():
                    break
                attempt += 1
                if attempt > 5:
                    raise
                delay = min(10.0, 1.5 * attempt)
                self.overlay.set_status("reconnecting")
                print(
                    f"\n⚠️  Live session error ({type(exc).__name__}: {exc}). "
                    f"Reconnecting in {delay:.1f}s ({attempt}/5)...",
                    flush=True,
                )
                await asyncio.sleep(delay)

    async def _run_interactions_loop(
        self,
        client: genai.Client,
        sys_inst: str,
        audio: AudioIO | None,
        ptt_events: asyncio.Queue[str],
    ) -> None:
        attempt = 0
        interaction_id: str | None = None
        create_kwargs = self._build_interactions_create_kwargs(sys_inst)

        while not self._stop_event.is_set() and not self.overlay._stop_requested.is_set():
            reconnect_same_id = False
            try:
                if interaction_id is None:
                    interaction = await client.aio.interactions.create(**create_kwargs)
                    interaction_id = interaction.id

                async with client.aio.interactions.connect(
                    interaction_id, api_version="v1beta"
                ) as session:
                    attempt = 0
                    self.overlay.set_status(
                        "stopped" if self.safety.interrupted else
                        "hands_free_idle" if self.persistent_mode else "idle"
                    )
                    self._mark_active(20.0)
                    await self._send_interactions_screen_frame(session)
                    await asyncio.sleep(0.15)

                    tool_queue: asyncio.Queue[tuple[str, str, dict[str, Any], int, int | None, float]] = asyncio.Queue()
                    reconnect_flag = asyncio.Event()

                    tasks = [
                        asyncio.create_task(
                            self._interactions_receive_loop(session, audio, tool_queue, reconnect_flag),
                            name="interactions_receive",
                        ),
                        asyncio.create_task(
                            self._interactions_tool_worker(session, audio, tool_queue),
                            name="interactions_tools",
                        ),
                        asyncio.create_task(
                            self._interactions_screen_loop(session),
                            name="interactions_screen",
                        ),
                        asyncio.create_task(self._watch_stop(), name="stop_watcher"),
                    ]
                    if self.text_only:
                        tasks.append(
                            asyncio.create_task(
                                self._interactions_text_input_loop(session),
                                name="interactions_text_in",
                            )
                        )
                    else:
                        assert audio is not None
                        tasks.append(
                            asyncio.create_task(
                                self._interactions_audio_send_loop(session, audio, ptt_events),
                                name="interactions_audio_send",
                            )
                        )

                    done, pending = await asyncio.wait(
                        tasks, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)

                    reconnect_same_id = reconnect_flag.is_set()

                    if self._stop_event.is_set() or self.overlay._stop_requested.is_set():
                        with contextlib.suppress(Exception):
                            await session.complete()
                        break

                    for task in done:
                        exc = task.exception()
                        if exc is not None and not isinstance(exc, asyncio.CancelledError):
                            raise exc

                    if reconnect_same_id:
                        self.overlay.set_status("reconnecting")
                        print("\n🔄 Server requested reconnection; resuming same interaction...", flush=True)
                        continue

                    # Clean close -> start fresh interaction
                    interaction_id = None
                    attempt += 1
                    delay = min(8.0, 1.5 * attempt)
                    self.overlay.set_status("reconnecting")
                    print(f"\n🔄 Session ended; reconnecting in {delay:.1f}s...", flush=True)
                    await asyncio.sleep(delay)

            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._stop_event.is_set() or self.overlay._stop_requested.is_set():
                    break
                interaction_id = None
                attempt += 1
                if attempt > 5:
                    raise
                delay = min(10.0, 1.5 * attempt)
                self.overlay.set_status("reconnecting")
                print(
                    f"\n⚠️  Live Interactions error ({type(exc).__name__}: {exc}). "
                    f"Reconnecting in {delay:.1f}s ({attempt}/5)...",
                    flush=True,
                )
                await asyncio.sleep(delay)

    async def _interactions_screen_loop(self, session) -> None:
        # Live Interactions drops frames > 1 FPS silently; cap at <= 1 FPS.
        interval = max(1.0, 1.0 / max(0.2, self.settings.fps))
        last_sent = time.monotonic()
        while not self._stop_event.is_set():
            await asyncio.sleep(interval)
            now = time.monotonic()
            should_stream = (
                (self._is_duplex and self.persistent_mode)
                or now <= self._active_until
                or (self._is_duplex and (now - last_sent) >= 4.0)
            )
            if should_stream and not self.safety.interrupted and not self._in_tool_call:
                await self._send_interactions_screen_frame(session)
                last_sent = time.monotonic()

    async def _interactions_audio_send_loop(
        self, session, audio: AudioIO, ptt_events: asyncio.Queue[str]
    ) -> None:
        keepalive_bytes = int(self.settings.input_sample_rate * 2 * 0.1)  # 100ms 16-bit mono PCM
        silence_b64 = base64.b64encode(bytes(keepalive_bytes)).decode("ascii")

        async def handle_ptt() -> None:
            while not self._stop_event.is_set():
                ev = await ptt_events.get()
                if ev == "start":
                    print("\n🎤 Listening...", end="", flush=True)
                    await self._send_interactions_screen_frame(session)
                elif ev == "end":
                    if not self._is_duplex:
                        print(" sent.", flush=True)

        async def stream_audio() -> None:
            while not self._stop_event.is_set():
                try:
                    chunk = await asyncio.wait_for(audio.mic_queue.get(), timeout=0.1)
                    await session.send(
                        {
                            "event_type": "input.audio.append",
                            "data": base64.b64encode(chunk).decode("ascii"),
                        }
                    )
                except asyncio.TimeoutError:
                    if self._is_duplex:
                        # Duplex 1 requires continuous 16 kHz PCM keepalive every 100-500ms
                        # so full-duplex inference never stalls or hits the 60s idle timeout.
                        await session.send(
                            {
                                "event_type": "input.audio.append",
                                "data": silence_b64,
                            }
                        )

        await asyncio.gather(handle_ptt(), stream_audio())

    async def _interactions_text_input_loop(self, session) -> None:
        while not self._stop_event.is_set():
            prompt = await asyncio.to_thread(input, "\nYou> ")
            prompt = prompt.strip()
            if not prompt:
                continue
            if prompt.lower() in ("quit", "exit"):
                self._stop_event.set()
                return
            self.safety.reset_kill_switch()
            self._mark_active(20.0)
            self.overlay.set_status("acting", "thinking...")
            await self._send_interactions_screen_frame(session)
            await session.send(
                {
                    "event_type": "input",
                    "content": [{"type": "text", "text": prompt}],
                }
            )

    async def _interactions_tool_worker(
        self,
        session,
        audio: AudioIO | None,
        tool_queue: asyncio.Queue[tuple[str, str, dict[str, Any], int, int | None, float]],
    ) -> None:
        failed_epoch: int | None = None
        failed_cutoff: float = 0.0
        while not self._stop_event.is_set():
            item = await tool_queue.get()
            if len(item) == 6:
                call_id, name, args, call_epoch, obs_id, enqueued_at = item
            elif len(item) == 5:
                call_id, name, args, call_epoch, obs_id = item
                enqueued_at = time.monotonic()
            else:
                call_id, name, args = item[:3]
                call_epoch = self.safety.epoch
                obs_id = self._last_sent_observation_id
                enqueued_at = time.monotonic()
            self._in_tool_call = True
            if audio is not None and not self._is_duplex:
                audio.set_vad_enabled(False)
            self._mark_active(20.0)
            settle_s = 0.2
            # Only skip calls that were ALREADY queued in the same burst before a failure;
            # never block new recovery calls the model sends after receiving the error.
            same_burst_failed = (
                failed_epoch is not None
                and failed_epoch == call_epoch
                and enqueued_at <= failed_cutoff
            )
            try:
                if self.safety.gate.is_current(call_epoch) and not same_burst_failed:
                    self.overlay.set_status("acting", _short_tool_label(name, args))
                print(f"\n⚙️  [tool] {name}({args})", flush=True)
                result, outcome = await self._execute_tool_call(
                    call_id,
                    name,
                    args,
                    epoch=call_epoch,
                    observation_id=obs_id,
                    prior_failed=same_burst_failed,
                )
                if outcome == "failed" and not same_burst_failed:
                    failed_epoch = call_epoch
                    failed_cutoff = time.monotonic()
                print(f"   -> {result}", flush=True)
                self._show_tool_result(name, result, audio)
                is_err = "error" in result or outcome == "failed"
                await session.send(
                    {
                        "event_type": "function_result",
                        "call_id": call_id,
                        "name": name,
                        "is_error": is_err,
                        "result": result,
                    }
                )
                if not is_err:
                    if name in (
                        "open_app",
                        "open_url",
                        "run_in_terminal",
                        "browser_navigate",
                        "browser_switch_tab",
                    ):
                        settle_s = 0.6
                    await asyncio.sleep(settle_s)
                    await self._send_interactions_screen_frame(session)
            finally:
                self._in_tool_call = False
                if audio is not None and not self._is_duplex:
                    audio.set_vad_enabled(self.persistent_mode and not self.safety.interrupted)

    async def _interactions_receive_loop(
        self,
        session,
        audio: AudioIO | None,
        tool_queue: asyncio.Queue[tuple[str, str, dict[str, Any], int, int | None, float]],
        reconnect_flag: asyncio.Event,
    ) -> None:
        transcripts: dict[str, tuple[str, list[str]]] = {}
        async for event in session.receive():
            etype = getattr(event, "event_type", None)
            if etype == "output.audio.append":
                data = getattr(event, "data", None)
                if data and audio is not None and not self.safety.interrupted:
                    self.overlay.set_status("speaking")
                    audio.enqueue_output(base64.b64decode(data))
            elif etype == "output.interrupted":
                self.safety.advance_turn()
                if audio is not None and not self.safety.interrupted:
                    audio.clear_output()
            elif etype == "output.audio.stop":
                if not self.safety.interrupted and not self._in_tool_call:
                    idle_state = "hands_free_idle" if self.persistent_mode else "idle"
                    self.overlay.set_status(idle_state)
            elif etype == "interaction.status_update":
                if (
                    getattr(event, "status", None) == "idle"
                    and not self.safety.interrupted
                    and not self._in_tool_call
                ):
                    idle_state = "hands_free_idle" if self.persistent_mode else "idle"
                    self.overlay.set_status(idle_state)
            elif etype == "output.transcript.start":
                tid = getattr(event, "transcript_id", None)
                if tid:
                    source = getattr(event, "source", "model") or "model"
                    transcripts[tid] = (source, [])
            elif etype == "output.transcript.delta":
                if (
                    getattr(event, "transcription_type", None) != "interim"
                    and getattr(event, "text", None)
                ):
                    tid = getattr(event, "transcript_id", None)
                    if tid and tid in transcripts:
                        transcripts[tid][1].append(event.text)
                    else:
                        print(event.text, end="", flush=True)
            elif etype == "output.transcript.stop":
                tid = getattr(event, "transcript_id", None)
                entry = transcripts.pop(tid, None) if tid else None
                if entry and entry[1] and not (entry[0] == "model" and self.safety.interrupted):
                    print(f"\n[{entry[0]}] {''.join(entry[1]).strip()}", flush=True)
            elif etype == "function_call":
                call_id = getattr(event, "call_id", "")
                name = getattr(event, "name", "")
                args = dict(getattr(event, "arguments", None) or {})
                await tool_queue.put(
                    (call_id, name, args, self.safety.epoch, self._last_sent_observation_id, time.monotonic())
                )
            elif etype == "interaction.requires_reconnection":
                reconnect_flag.set()
                return
            elif etype in ("interaction.completed", "interaction.cancelled", "interaction.canceled"):
                return
            elif etype == "error":
                err = getattr(event, "error", event)
                print(f"\n⚠️  Live Interactions server error: {err}", flush=True)
                return

    async def _watch_stop(self) -> None:
        while not self._stop_event.is_set() and not self.overlay._stop_requested.is_set():
            await asyncio.sleep(0.1)
        self._stop_event.set()

    async def _screen_loop(self, session) -> None:
        interval = 1.0 / max(0.2, self.settings.fps)
        while not self._stop_event.is_set():
            await asyncio.sleep(interval)
            if (
                time.monotonic() <= self._active_until
                and not self.safety.interrupted
                and not self._in_tool_call
            ):
                await self._send_screen_frame(session)

    async def _audio_send_loop(
        self, session, audio: AudioIO, ptt_events: asyncio.Queue[str]
    ) -> None:
        async def handle_ptt() -> None:
            while not self._stop_event.is_set():
                ev = await ptt_events.get()
                if ev == "start":
                    print("\n🎤 Listening...", end="", flush=True)
                    await self._send_screen_frame(session)
                elif ev == "end":
                    while not audio.mic_queue.empty():
                        chunk = audio.mic_queue.get_nowait()
                        await session.send_realtime_input(
                            audio=types.Blob(
                                data=chunk,
                                mime_type=f"audio/pcm;rate={self.settings.input_sample_rate}",
                            )
                        )
                    await session.send_realtime_input(audio_stream_end=True)
                    print(" sent.", flush=True)

        async def stream_mic() -> None:
            mime = f"audio/pcm;rate={self.settings.input_sample_rate}"
            while not self._stop_event.is_set():
                chunk = await audio.mic_queue.get()
                await session.send_realtime_input(audio=types.Blob(data=chunk, mime_type=mime))

        await asyncio.gather(handle_ptt(), stream_mic())

    async def _text_input_loop(self, session) -> None:
        while not self._stop_event.is_set():
            prompt = await asyncio.to_thread(input, "\nYou> ")
            prompt = prompt.strip()
            if not prompt:
                continue
            if prompt.lower() in ("quit", "exit"):
                self._stop_event.set()
                return
            self.safety.reset_kill_switch()
            self._mark_active(20.0)
            self.overlay.set_status("acting", "thinking...")
            await self._send_screen_frame(session)
            await session.send_realtime_input(text=prompt)

    async def _receive_loop(self, session, audio: AudioIO | None) -> None:
        while not self._stop_event.is_set():
            received_any = False
            async for response in session.receive():
                received_any = True
                server_content = getattr(response, "server_content", None)
                if server_content is not None:
                    if getattr(server_content, "interrupted", False):
                        if not self.safety.interrupted:
                            self.safety.advance_turn()
                            if audio is not None:
                                audio.clear_output()

                    model_turn = getattr(server_content, "model_turn", None)
                    if model_turn and getattr(model_turn, "parts", None):
                        for part in model_turn.parts:
                            if getattr(part, "text", None):
                                print(part.text, end="", flush=True)
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None) and audio is not None and not self.safety.interrupted:
                                self.overlay.set_status("speaking")
                                audio.enqueue_output(inline.data)

                    if getattr(server_content, "turn_complete", False):
                        if not self.safety.interrupted:
                            idle_state = "hands_free_idle" if self.persistent_mode else "idle"
                            self.overlay.set_status(idle_state)

                tool_call = getattr(response, "tool_call", None)
                if tool_call and getattr(tool_call, "function_calls", None):
                    self._in_tool_call = True
                    if audio is not None:
                        audio.set_vad_enabled(False)
                    self._mark_active(20.0)
                    settle_s = 0.2
                    batch_epoch = self.safety.epoch
                    obs_id = self._last_sent_observation_id
                    prior_failed = False
                    try:
                        responses: list[types.FunctionResponse] = []
                        for fc in tool_call.function_calls:
                            name = fc.name
                            args = dict(fc.args) if fc.args else {}
                            call_id = str(getattr(fc, "id", "") or "")
                            if self.safety.gate.is_current(batch_epoch) and not prior_failed:
                                self.overlay.set_status("acting", _short_tool_label(name, args))
                            print(f"\n⚙️  [tool] {name}({args})", flush=True)
                            result, outcome = await self._execute_tool_call(
                                call_id,
                                name,
                                args,
                                epoch=batch_epoch,
                                observation_id=obs_id,
                                prior_failed=prior_failed,
                            )
                            if outcome == "failed":
                                prior_failed = True
                            print(f"   -> {result}", flush=True)
                            self._show_tool_result(name, result, audio)
                            responses.append(
                                types.FunctionResponse(name=name, id=fc.id, response=result)
                            )
                            if outcome != "failed" and name in (
                                "open_app",
                                "open_url",
                                "run_in_terminal",
                                "browser_navigate",
                                "browser_switch_tab",
                            ):
                                settle_s = 0.6

                        # Send tool response FIRST before streaming a fresh post-action frame
                        await session.send_tool_response(function_responses=responses)
                        await asyncio.sleep(settle_s)
                        await self._send_screen_frame(session)
                    finally:
                        self._in_tool_call = False
                        if audio is not None:
                            audio.set_vad_enabled(self.persistent_mode and not self.safety.interrupted)

            if not received_any:
                print("\n🔌 Live session closed by server.", flush=True)
                break
