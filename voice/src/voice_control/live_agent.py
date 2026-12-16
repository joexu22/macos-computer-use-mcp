"""Gemini Live API real-time voice + screen + computer-use session with auto-reconnect & HUD."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Callable

from google import genai
from google.genai import types

from .actions import MacController, SafetyController
from .audio import AudioIO
from .config import Settings
from .hotkeys import HotkeyManager
from .overlay import NullOverlay, OverlayController
from .planner import PrecisionPlanner
from .screen import capture_screen
from .sfx import sfx_action_fail, sfx_action_hit, sfx_kill_switch, sfx_listen_send, sfx_listen_start
from .tools import build_computer_use_tools, dispatch_tool_call


SYSTEM_INSTRUCTION = """You are a fast, voice-first macOS desktop & terminal control assistant (Cheap Skydive for macOS).
Treat the Mac like a responsive game world: precise targets, immediate actions, and crisp feedback.
You receive live voice commands and live screenshots of the user's primary macOS display.
Take action directly using your tools whenever the user asks you to do something — and NEVER claim you completed an action unless the tool actually returned success.

Rules:
1. Every screenshot has yellow numbered Set-of-Mark badges [1..40] on clickable buttons/links/fields, PLUS a cyan 0..1000 coordinate grid (100..900) and a pink crosshair at the live cursor.
   - ALWAYS prefer `click_element(id)` and `type_into_element(id, text)` whenever the target has a yellow badge number!
   - Fall back to `click(x, y)` on the cyan grid only for unlabeled canvases/images.
   - NEVER run `screencapture` or PIL pixel-sampling scripts via `run_shell_command`.
2. Browser, terminal & app control:
   - For Safari or Chrome navigation/tabs, prefer `browser_navigate`, `browser_list_tabs`, and `browser_switch_tab` over clicking tiny browser toolbars.
   - NEVER type into the `voice-control` log terminal window itself.
   - Use `run_shell_command` (background) or `run_in_terminal` (visible Terminal) for shell commands.
   - Use `open_app` for apps, `type_and_submit` for OTHER focused apps/CLIs, and `highlight(x, y, label)` to point something out on screen.
3. Use snappy 3–8 word spoken callouts, with no rambling or running commentary.
   - Before acting: "Locked on, clicking #14" or "Switching to GitHub tab". After confirmed success: "Scrolled down".
   - Chain obvious follow-up actions within the user's request without asking at every step; check tool results and fresh screen state before choosing the next target.
   - Stop on failure, ambiguity, or interruption; give one brief, truthful callout. Never announce success before the tool result.
4. Never delete files, run destructive shell commands, empty trash, send emails/messages, submit purchases, or quit apps with unsaved work without asking the user first.
"""

TWO_BRAIN_SYSTEM_INSTRUCTION = """You are Brain 1: the fast, voice-first front-end for Cheap Skydive on macOS.
You have an experimental background executor — Brain 2 (`execute_task(goal)`) — that uses a vision+reasoning model, the macOS Accessibility UI tree, and before/after screen diff verification.

CRITICAL HONESTY & DELEGATION RULES:
1. NEVER claim you clicked, navigated, typed, or completed an action unless a tool actually returned verified success! If a tool failed or was refused, tell the user honestly.
2. Call `execute_task(goal)` for complex multi-step UI workflows, form filling, or precision clicking, then report Brain 2's verified result in a crisp 3–8 word callout where possible. No rambling. Chain obvious authorized follow-ups; stop on failure, ambiguity, or interruption.
3. Handle trivial 1-step requests directly (`highlight`, `open_app`, `open_url`, single `run_shell_command`, quick Q&A).
4. NEVER run `screencapture` or PIL pixel-sampling scripts via `run_shell_command`, and NEVER type into the `voice-control` log terminal window itself.
5. Never delete files, run destructive shell commands, empty trash, send emails/messages, submit purchases, or quit apps with unsaved work without asking the user first.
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
    if name == "run_shell_command" and message.startswith("Exit "):
        return "success" if message.startswith("Exit 0:") else "failed"
    if name == "execute_task":
        return "success" if message.startswith("Verified done:") else "failed"
    if not message or re.match(
        r"^(Refused:|Failed\b|Could not\b|Unknown (key|modifier|tool):|"
        r"User declined\b|Action aborted:|Aborted:|.* interrupted by kill switch\.|"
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
        self.overlay: OverlayController = overlay if overlay is not None else NullOverlay()
        self.safety = SafetyController(
            dry_run=settings.dry_run,
            confirm_sensitive=settings.confirm_sensitive,
        )
        self.controller = MacController(
            self.safety,
            on_visual_cue=self.overlay.show_cue,
        )
        self.planner: PrecisionPlanner | None = (
            PrecisionPlanner(
                api_key=settings.api_key,
                controller=self.controller,
                model=settings.planner_model,
                max_steps=settings.planner_max_steps,
                on_progress=lambda step, total, detail: self.overlay.set_status(
                    "acting", f"Brain2 [{step}/{total}] {detail}"
                ),
            )
            if settings.two_brain and settings.api_key
            else None
        )
        self._active_until = 0.0
        self._in_tool_call = False
        self._stop_event = asyncio.Event()

    def request_stop(self) -> None:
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
            )
            await session.send_realtime_input(
                video=types.Blob(data=frame.jpeg_bytes, mime_type="image/jpeg")
            )
        except Exception as exc:
            print(f"[screen] capture error: {exc}", flush=True)

    async def run(self) -> None:
        if not self.settings.api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Add it to voice/.env or export GEMINI_API_KEY."
            )

        loop = asyncio.get_running_loop()
        client = genai.Client(
            api_key=self.settings.api_key,
            http_options={"api_version": "v1beta"},
        )

        modalities = ["TEXT"] if self.text_only else ["AUDIO"]
        sys_inst = TWO_BRAIN_SYSTEM_INSTRUCTION if self.settings.two_brain else SYSTEM_INSTRUCTION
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
                hands_free=self.settings.hands_free,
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
                audio.set_vad_enabled(self.persistent_mode)
            self.overlay.set_status("hands_free_idle" if self.persistent_mode else "idle")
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
                audio.set_vad_enabled(False)
                audio.clear_output()
                self._play_sfx(audio, sfx_kill_switch)
            print("\n🛑 KILL SWITCH ACTIVATED (double-Esc). Persistent OFF. Hold ⌃⌥⌘ to talk; ⌃⌥⌘ Space to resume persistent.", flush=True)

        hotkeys = HotkeyManager(
            on_ptt_start=on_ptt_start,
            on_ptt_end=on_ptt_end,
            on_kill_switch=on_kill_switch,
            on_toggle_persistent=on_toggle_persistent,
            double_esc_window_s=self.settings.double_esc_window_s,
        )
        hotkeys.start()

        print("\033]0;voice-control (background)\007", end="", flush=True)
        if self.text_only:
            mode_label = "TEXT-ONLY"
        elif self.settings.hands_free:
            mode_label = f"HANDS-FREE VAD (threshold={self.settings.vad_rms_threshold:.0f}, ⌃⌥⌘ override)"
        else:
            mode_label = "VOICE (hold Control+Option+Command to talk)"
        dry_label = " [DRY-RUN]" if self.settings.dry_run else ""
        brain_info = (
            f"Brain1={self.settings.model} + Brain2={self.settings.planner_model}"
            if self.settings.two_brain
            else f"model={self.settings.model}"
        )
        print(f"🎙️  voice-control connected -> {brain_info} | {mode_label}{dry_label}")
        print("⌃⌥⌘ Space = persistent ON/OFF (continuous hands-free listening).")
        print("🛑 Double-tap Esc anytime for instant stop. Press Ctrl+C to quit.\n", flush=True)

        attempt = 0
        try:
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
                        await self._send_screen_frame(session)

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
        finally:
            self.overlay.set_status("idle")
            if hotkeys is not None:
                hotkeys.stop()
            if audio is not None:
                audio.stop()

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
                    if getattr(server_content, "interrupted", False) and audio is not None and not self.safety.interrupted:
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
                    try:
                        responses: list[types.FunctionResponse] = []
                        for fc in tool_call.function_calls:
                            name = fc.name
                            args = dict(fc.args) if fc.args else {}
                            if not self.safety.interrupted:
                                self.overlay.set_status("acting", _short_tool_label(name, args))
                            print(f"\n⚙️  [tool] {name}({args})", flush=True)
                            if self.safety.interrupted:
                                result = {"error": "Action aborted: kill switch is active."}
                            else:
                                result = await asyncio.to_thread(
                                    dispatch_tool_call,
                                    self.controller,
                                    name,
                                    args,
                                    planner=self.planner,
                                )
                            print(f"   -> {result}", flush=True)
                            self._show_tool_result(name, result, audio)
                            responses.append(
                                types.FunctionResponse(name=name, id=fc.id, response=result)
                            )
                            if name in ("open_app", "open_url", "run_in_terminal", "browser_navigate", "browser_switch_tab"):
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
