"""Comprehensive unit and local integration tests for voice-control."""

from __future__ import annotations

import asyncio
import time

from google.genai import types

from voice_control.actions import (
    MacController,
    SafetyController,
    is_sensitive_shell_command,
    is_sensitive_shortcut,
)
from voice_control.audio import AudioIO
from voice_control.hotkeys import HotkeyManager
from voice_control.live_agent import SYSTEM_INSTRUCTION, _short_tool_label
from voice_control.overlay import NullOverlay, OverlayController
from voice_control.screen import capture_screen, get_logical_screen_size, norm_to_logical
from voice_control.tools import build_computer_use_tools, dispatch_tool_call


def test_tool_schema_and_live_config() -> None:
    tools_default = build_computer_use_tools(include_planner=False)
    names_default = {d.name for d in tools_default.function_declarations}
    assert "execute_task" not in names_default
    assert "get_ui_elements" in names_default

    tools = build_computer_use_tools(include_planner=True)
    names = {d.name for d in tools.function_declarations}
    expected = {
        "execute_task",
        "get_ui_elements",
        "click_element",
        "type_into_element",
        "browser_navigate",
        "browser_list_tabs",
        "browser_switch_tab",
        "click",
        "move_mouse",
        "drag",
        "scroll",
        "type_text",
        "type_and_submit",
        "run_shell_command",
        "run_in_terminal",
        "manage_windows",
        "run_applescript",
        "mac_exec",
        "press_key",
        "open_app",
        "open_url",
        "get_active_app",
        "list_windows",
        "highlight",
        "wait",
    }
    assert names == expected
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=SYSTEM_INSTRUCTION,
        tools=[tools],
    )
    assert cfg.tools is not None


def test_normalized_coordinate_mapping_and_clamping() -> None:
    w, h = get_logical_screen_size()
    assert w > 0 and h > 0
    assert norm_to_logical(0, 0) == (0.0, 0.0)
    assert norm_to_logical(500, 500) == (w / 2.0, h / 2.0)
    assert norm_to_logical(1000, 1000) == (w, h)
    # Clamping out-of-range values
    assert norm_to_logical(-50, 1500) == (0.0, h)


def test_screen_capture_jpeg() -> None:
    frame = capture_screen(max_width=640, jpeg_quality=70)
    assert frame.encoded_width <= 640
    assert frame.encoded_height > 0
    assert frame.jpeg_bytes[:2] == b"\xff\xd8"  # Valid JPEG SOI header


def test_safety_guards_and_kill_switch() -> None:
    assert is_sensitive_shortcut("q", ["cmd"]) is True
    assert is_sensitive_shortcut("backspace", ["cmd", "shift"]) is True
    assert is_sensitive_shortcut("c", ["cmd"]) is False

    assert is_sensitive_shell_command("rm -rf /tmp/x") is True
    assert is_sensitive_shell_command("sudo echo hi") is True
    assert is_sensitive_shell_command("git push --force") is True
    assert is_sensitive_shell_command("git status") is False

    safety = SafetyController(dry_run=True)
    ctrl = MacController(safety)
    res = dispatch_tool_call(ctrl, "click", {"x": 500, "y": 500})
    assert "[DRY RUN]" in res["result"]

    safety.trigger_kill_switch()
    res2 = dispatch_tool_call(ctrl, "type_text", {"text": "hello"})
    assert "kill switch" in res2["result"].lower()

    safety.reset_kill_switch()
    res3 = dispatch_tool_call(ctrl, "open_url", {"url": "https://news.ycombinator.com", "app": "Safari"})
    assert "[DRY RUN]" in res3["result"] and "Safari" in res3["result"]


def test_safe_live_tools_and_visual_cue_callback() -> None:
    cues: list[tuple[float, float, str, float]] = []
    ctrl = MacController(
        SafetyController(dry_run=False, confirm_sensitive=True),
        on_visual_cue=lambda x, y, lbl, dur: cues.append((x, y, lbl, dur)),
    )

    shell_out = dispatch_tool_call(ctrl, "run_shell_command", {"command": "echo skydive_ok"})
    assert "Exit 0:" in shell_out["result"] and "skydive_ok" in shell_out["result"]

    win_out = dispatch_tool_call(ctrl, "list_windows", {})
    assert "result" in win_out and len(win_out["result"]) > 0

    hl_out = dispatch_tool_call(ctrl, "highlight", {"x": 400, "y": 300, "label": "Look here", "duration": 1.5})
    assert "Highlighted" in hl_out["result"]
    assert cues == [(400.0, 300.0, "Look here", 1.5)]


def test_audio_preroll_and_output_clear() -> None:
    async def _run() -> None:
        loop = asyncio.get_running_loop()
        audio = AudioIO(loop, chunk_ms=40, preroll_ms=200)
        # Simulate 3 mic callbacks while NOT recording -> stored in pre-roll
        dummy = b"\x01\x02" * 640
        for _ in range(3):
            audio._input_callback(dummy, 640, None, None)
        await asyncio.sleep(0.02)
        assert audio.mic_queue.qsize() == 0

        # Starting recording flushes the 3 pre-roll chunks into mic_queue
        audio.set_recording(True)
        await asyncio.sleep(0.02)
        assert audio.mic_queue.qsize() == 3

        audio.enqueue_output(b"\x00" * 1000)
        assert audio.has_pending_output() is True
        audio.clear_output()
        assert audio.has_pending_output() is False

    asyncio.run(_run())


def test_hotkey_manager_lifecycle() -> None:
    hk = HotkeyManager(
        on_ptt_start=lambda: None,
        on_ptt_end=lambda: None,
        on_kill_switch=lambda: None,
    )
    hk.start()
    time.sleep(0.08)
    assert hk.ptt_active is False
    hk.stop()


def test_overlay_controller_and_labels() -> None:
    ctrl = OverlayController()
    ctrl.set_status("listening")
    ctrl.show_cue(500, 500, "Target", 1.2)
    ctrl.stop()
    assert ctrl._stop_requested.is_set()

    null = NullOverlay()
    null.set_status("idle")
    null.show_cue(100, 100, "x", 1.0)
    null.stop()

    assert _short_tool_label("run_shell_command", {"command": "git status"}) == "$ git status"
    assert _short_tool_label("open_url", {"url": "https://example.com"}) == "open_url(https://example.com)"


def test_hands_free_vad_and_echo_gate() -> None:
    async def _run() -> None:
        loop = asyncio.get_running_loop()
        events: list[str] = []
        audio = AudioIO(
            loop,
            chunk_ms=40,
            preroll_ms=120,
            hands_free=True,
            vad_rms_threshold=400.0,
            vad_silence_ms=120,
            echo_tail_s=0.2,
            on_speech_start=lambda: events.append("start"),
            on_speech_end=lambda: events.append("end"),
        )

        import numpy as np

        quiet = (np.zeros(640, dtype=np.int16)).tobytes()
        loud = (np.full(640, 2000, dtype=np.int16)).tobytes()

        # Quiet chunks stay in pre-roll and don't trigger VAD
        for _ in range(3):
            audio._input_callback(quiet, 640, None, None)
        await asyncio.sleep(0.02)
        assert events == []
        assert audio.mic_queue.qsize() == 0

        # Single loud spike (40ms) should NOT trigger (2-chunk debounce filters clicks/taps)
        audio._input_callback(loud, 640, None, None)
        await asyncio.sleep(0.02)
        assert events == []

        # Second consecutive loud chunk triggers speech start + flushes pre-roll (maxlen=3)
        audio._input_callback(loud, 640, None, None)
        await asyncio.sleep(0.02)
        assert events == ["start"]
        assert audio.mic_queue.qsize() == 3

        # 3 quiet chunks (120ms) end speech
        for _ in range(3):
            audio._input_callback(quiet, 640, None, None)
        await asyncio.sleep(0.02)
        assert events == ["start", "end"]

        # Echo gate: while speaker has queued output, loud mic input must NOT trigger VAD
        audio.enqueue_output(b"\x01\x02" * 640)
        audio._input_callback(loud, 640, None, None)
        await asyncio.sleep(0.02)
        assert events == ["start", "end"]

    asyncio.run(_run())


def test_a11y_inspector_and_planner_helpers() -> None:
    from voice_control.a11y import format_frontmost_ui
    from voice_control.planner import compute_frame_diff_pct, parse_planner_json

    ui_summary = format_frontmost_ui()
    assert isinstance(ui_summary, str) and len(ui_summary) > 0

    f1 = capture_screen(max_width=320, jpeg_quality=60, annotate_grid=False)
    diff_same = compute_frame_diff_pct(f1.jpeg_bytes, f1.jpeg_bytes)
    assert diff_same == 0.0

    parsed = parse_planner_json('```json\n{"status": "done", "summary": "ok"}\n```')
    assert parsed["status"] == "done" and parsed["summary"] == "ok"


def test_som_badges_and_browser_tools() -> None:
    from voice_control.a11y import _SOM_ELEMENTS, UIElementInfo

    # Inject a synthetic SoM element and verify click_element / type_into_element dry-run lookup
    _SOM_ELEMENTS[99] = UIElementInfo("AXButton", "TestSubmit", 500, 300, 80, 30)
    ctrl = MacController(SafetyController(dry_run=True))

    res_click = dispatch_tool_call(ctrl, "click_element", {"element_id": 99})
    assert "TestSubmit" in res_click["result"] and "[DRY RUN]" in res_click["result"]

    res_type = dispatch_tool_call(ctrl, "type_into_element", {"element_id": 99, "text": "hello"})
    assert "TestSubmit" in res_type["result"] and "[DRY RUN]" in res_type["result"]

    res_nav = dispatch_tool_call(ctrl, "browser_navigate", {"url": "https://news.ycombinator.com", "browser": "Safari"})
    assert "[DRY RUN]" in res_nav["result"] and "Safari" in res_nav["result"]

    res_sw = dispatch_tool_call(ctrl, "browser_switch_tab", {"query": "github", "browser": "Google Chrome"})
    assert "[DRY RUN]" in res_sw["result"] and "Google Chrome" in res_sw["result"]

    res_tabs = dispatch_tool_call(ctrl, "browser_list_tabs", {"browser": "Google Chrome"})
    assert "result" in res_tabs and "Google Chrome" in res_tabs["result"]


def test_duplex_and_live_interactions_config_and_tools() -> None:
    from voice_control.config import (
        DEFAULT_LIVE_MODEL,
        DUPLEX_MODEL,
        LIVE_1_MODEL,
        Settings,
        is_duplex_model,
        is_live_interactions_model,
    )
    from voice_control.live_agent import VoiceControlAgent
    from voice_control.tools import build_interactions_tools

    assert DEFAULT_LIVE_MODEL == DUPLEX_MODEL == "gemini-live-duplex-1"
    assert is_live_interactions_model(DUPLEX_MODEL) is True
    assert is_live_interactions_model(LIVE_1_MODEL) is True
    assert is_live_interactions_model("gemini-4-live") is False
    assert is_duplex_model(DUPLEX_MODEL) is True
    assert is_duplex_model(LIVE_1_MODEL) is False

    tools = build_interactions_tools(include_planner=False)
    assert len(tools) == 24
    for t in tools:
        assert t["type"] == "function"
        assert isinstance(t["name"], str) and t["name"]
        assert t["parameters"]["type"] == "object"

    # Duplex 1 clamps thinking_level='minimal' -> 'low', sets store=False, omits vad_mode
    agent_duplex = VoiceControlAgent(
        Settings(api_key="test", model=DUPLEX_MODEL, thinking_level="minimal")
    )
    kwargs = agent_duplex._build_interactions_create_kwargs("sys")
    assert kwargs["store"] is False
    assert kwargs["model"] == DUPLEX_MODEL
    assert kwargs["generation_config"]["thinking_level"] == "low"
    assert "vad_mode" not in kwargs["generation_config"]["audio_config"]

    # Live 1 keeps thinking_level='minimal' and sets vad_mode='auto'
    agent_live1 = VoiceControlAgent(
        Settings(api_key="test", model=LIVE_1_MODEL, thinking_level="minimal")
    )
    kwargs1 = agent_live1._build_interactions_create_kwargs("sys")
    assert kwargs1["generation_config"]["thinking_level"] == "minimal"
    assert kwargs1["generation_config"]["audio_config"]["vad_mode"] == "auto"

    # Duplex 1 rejects --text-only cleanly
    agent_text = VoiceControlAgent(
        Settings(api_key="test", model=DUPLEX_MODEL),
        text_only=True,
    )
    try:
        asyncio.run(agent_text.run())
        assert False, "Expected RuntimeError for --text-only on Duplex 1"
    except RuntimeError as exc:
        assert "--text-only" in str(exc)


def test_continuous_mic_and_mocked_duplex_session() -> None:
    import base64
    from types import SimpleNamespace
    from voice_control.config import DUPLEX_MODEL, Settings
    from voice_control.live_agent import VoiceControlAgent

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        audio = AudioIO(loop, chunk_ms=40, continuous_mic=True)
        dummy = b"\x05\x00" * 640
        audio._input_callback(dummy, 640, None, None)
        await asyncio.sleep(0.02)
        assert audio.mic_queue.qsize() == 1

        audio.set_continuous_mic(False)
        audio._input_callback(dummy, 640, None, None)
        await asyncio.sleep(0.02)
        assert audio.mic_queue.qsize() == 1

        # Mocked Live Interactions session: audio out + function_call -> function_result + reconnect
        sent: list[dict] = []

        class FakeSession:
            async def send(self, payload: dict) -> None:
                sent.append(payload)

            async def receive(self):
                yield SimpleNamespace(
                    event_type="output.audio.append",
                    data=base64.b64encode(b"\x01\x02" * 160).decode("ascii"),
                )
                yield SimpleNamespace(
                    event_type="function_call",
                    call_id="call_1",
                    name="click",
                    arguments={"x": 500, "y": 500},
                )
                await asyncio.sleep(0.05)
                yield SimpleNamespace(event_type="interaction.requires_reconnection")

        agent = VoiceControlAgent(
            Settings(api_key="test", model=DUPLEX_MODEL, dry_run=True),
            overlay=NullOverlay(),
        )
        tool_q: asyncio.Queue = asyncio.Queue()
        reconnect_flag = asyncio.Event()
        session = FakeSession()

        worker = asyncio.create_task(agent._interactions_tool_worker(session, audio, tool_q))
        await agent._interactions_receive_loop(session, audio, tool_q, reconnect_flag)
        # Allow tool worker to process queued call
        await asyncio.sleep(0.35)
        agent.request_stop()
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass

        assert reconnect_flag.is_set() is True
        assert audio.has_pending_output() is True
        fn_results = [m for m in sent if m.get("event_type") == "function_result"]
        assert len(fn_results) == 1
        assert fn_results[0]["call_id"] == "call_1"
        assert fn_results[0]["name"] == "click"
        assert "[DRY RUN]" in fn_results[0]["result"]["result"]

    asyncio.run(_run())
