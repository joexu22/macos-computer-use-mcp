"""Game feedback regressions without opening audio devices or moving the real cursor."""

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from voice_control import actions, cli, sfx
from voice_control.actions import MacController, SafetyController
from voice_control.audio import AudioIO
from voice_control.config import Settings
from voice_control.live_agent import VoiceControlAgent, _tool_outcome
from voice_control.overlay import NullOverlay, OverlayController


CUES = [sfx.sfx_listen_start, sfx.sfx_listen_send, sfx.sfx_action_hit,
        sfx.sfx_action_fail, sfx.sfx_kill_switch]


@pytest.mark.parametrize("cue", CUES)
def test_procedural_pcm(cue):
    pcm = cue()
    assert isinstance(pcm, bytes) and len(pcm) % 2 == 0
    samples = np.frombuffer(pcm, dtype="<i2")
    assert samples.dtype == np.int16
    assert 0 < len(samples) <= sfx.SAMPLE_RATE * 0.25
    assert 0 < np.max(np.abs(samples.astype(np.int32))) < 8000
    assert samples[0] == samples[-1] == 0
    assert pcm == cue()


@pytest.mark.parametrize("muted", [False, True])
def test_mute_sfx_config_and_cli(monkeypatch, muted):
    assert Settings().mute_sfx is False
    assert Settings.from_env(mute_sfx=muted).mute_sfx is muted
    captured = []
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "run_permission_check", lambda settings: captured.append(settings) or 0)
    monkeypatch.setattr("sys.argv", ["voice-control", "--check-permissions"] + (["--mute-sfx"] if muted else []))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    assert captured[0].mute_sfx is muted


def test_sfx_mix_immediately_with_speech_and_clear():
    async def run():
        audio = AudioIO(asyncio.get_running_loop())
        audio.enqueue_output(np.full(8, 32000, dtype="<i2").tobytes())
        audio.enqueue_output(np.full(4, 2000, dtype="<i2").tobytes(), sfx=True)
        output = np.zeros(8, dtype=np.uint8)
        audio._output_callback(output, 4, None, None)
        assert np.all(output.view("<i2") == 32767)  # saturate, never wrap
        audio._output_callback(output, 4, None, None)
        assert np.all(output.view("<i2") == 32000)  # speech was not discarded
        audio.enqueue_output(sfx.sfx_action_hit(), sfx=True)
        assert audio.has_pending_output()
        audio.clear_output()
        assert not audio.has_pending_output()
        audio._output_callback(output, 4, None, None)
        assert not output.any()
    asyncio.run(run())


def test_listening_chime_does_not_end_hands_free_turn(monkeypatch):
    async def run():
        clock = [10.0]
        monkeypatch.setattr("voice_control.audio.time.monotonic", lambda: clock[0])
        events = []
        audio = AudioIO(asyncio.get_running_loop(), hands_free=True,
                        vad_silence_ms=80, on_speech_end=lambda: events.append("end"))
        audio._on_speech_start = lambda: (
            events.append("start"), audio.enqueue_output(sfx.sfx_listen_start(), sfx=True)
        )
        loud = np.full(640, 2000, dtype="<i2").tobytes()
        quiet = bytes(1280)
        for _ in range(5):
            audio._input_callback(loud, 640, None, None)
        assert events == ["start"]
        assert audio._vad_speaking
        await asyncio.sleep(0)
        assert audio.mic_queue.qsize() == 5  # chime must not discard spoken syllables
        output = np.zeros(len(sfx.sfx_listen_start()), dtype=np.uint8)
        audio._output_callback(output, len(output) // 2, None, None)
        clock[0] += 0.2
        audio._input_callback(loud, 640, None, None)
        audio._input_callback(quiet, 640, None, None)
        audio._input_callback(quiet, 640, None, None)
        assert events == ["start", "end"]
    asyncio.run(run())


@pytest.fixture
def fake_mouse(monkeypatch):
    clock = [0.0]
    events = []
    monkeypatch.setattr(actions.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(actions.time, "sleep", lambda dt: clock.__setitem__(0, clock[0] + dt))
    monkeypatch.setattr(actions.Quartz, "CGEventCreate", lambda _: None)
    monkeypatch.setattr(actions.Quartz, "CGEventGetLocation", lambda _: SimpleNamespace(x=0.0, y=0.0))
    monkeypatch.setattr(actions.Quartz, "CGEventCreateMouseEvent", lambda _, kind, point, btn: (kind, point, btn))
    monkeypatch.setattr(actions.Quartz, "CGEventPost", lambda _, event: events.append(event))
    monkeypatch.setattr(actions.Quartz, "CGEventSetIntegerValueField", lambda *a: None)
    monkeypatch.setattr(actions, "norm_to_logical", lambda x, y: (x, y))
    return events, clock


def test_glide_eases_out_and_lands_exactly(fake_mouse):
    events, clock = fake_mouse
    ctrl = MacController(SafetyController())
    assert ctrl._glide_mouse(100, 50)
    points = [event[1] for event in events]
    assert len(points) >= 8 and points[-1] == (100, 50)
    deltas = np.diff([x for x, y in points])
    assert np.all(deltas >= 0) and np.all(np.diff(deltas) <= 1e-9)
    assert clock[0] == pytest.approx(0.07)


@pytest.mark.parametrize("method", ["click", "move_mouse"])
def test_kill_switch_aborts_mid_glide_without_click_or_cue(fake_mouse, monkeypatch, method):
    events, _ = fake_mouse
    cues = []
    safety = SafetyController()
    ctrl = MacController(safety, on_visual_cue=lambda *a: cues.append(a))
    def post(_, event):
        events.append(event)
        if len(events) == 3:
            safety.trigger_kill_switch()
    monkeypatch.setattr(actions.Quartz, "CGEventPost", post)
    result = getattr(ctrl, method)(100, 50)
    assert "interrupted" in result
    assert len(events) == 3
    assert all(event[0] == actions.Quartz.kCGEventMouseMoved for event in events)
    assert not cues


@pytest.mark.parametrize("button", ["left", "right"])
def test_click_glides_before_button_events(fake_mouse, button):
    events, _ = fake_mouse
    cues = []
    ctrl = MacController(SafetyController(), on_visual_cue=lambda *a: cues.append(a))
    assert "Clicked" in ctrl.click(100, 50, button=button)
    down = actions.Quartz.kCGEventRightMouseDown if button == "right" else actions.Quartz.kCGEventLeftMouseDown
    up = actions.Quartz.kCGEventRightMouseUp if button == "right" else actions.Quartz.kCGEventLeftMouseUp
    assert len(events) > 3
    assert all(e[0] == actions.Quartz.kCGEventMouseMoved for e in events[:-2])
    assert events[-3][1] == (100, 50)
    assert [e[0] for e in events[-2:]] == [down, up]
    assert cues


def test_dry_run_never_glides(fake_mouse):
    events, _ = fake_mouse
    ctrl = MacController(SafetyController(dry_run=True))
    assert "[DRY RUN]" in ctrl.click(100, 50)
    assert "[DRY RUN]" in ctrl.move_mouse(100, 50)
    assert not events


@pytest.mark.parametrize("name,result,expected", [
    ("click", {"result": "Clicked left (1x) at (20, 30)."}, "success"),
    ("click", {"error": "ValueError: invalid"}, "failed"),
    ("click", {"result": "Action aborted: kill switch is active."}, "failed"),
    ("click_element", {"result": "Element #2 (Quit): User declined sensitive action: quit"}, "failed"),
    ("click_element", {"result": "Element #2 not found in latest screenshot"}, "failed"),
    ("click_element", {"result": "Element #2 (Test): [DRY RUN] Would execute: click"}, "preview"),
    ("open_url", {"result": "Refused: open_url only allows http:// or https:// URLs."}, "failed"),
    ("browser_switch_tab", {"result": "No Chrome tab matched: github"}, "failed"),
    ("run_shell_command", {"result": "Exit 2:\nerror"}, "failed"),
    ("run_shell_command", {"result": "Exit 0:\nFailed is just stdout here"}, "success"),
    ("execute_task", {"result": "Reached max steps (8) without full visual confirmation."}, "failed"),
    ("execute_task", {"result": "Verified done: Opened browser"}, "success"),
])
def test_tool_outcome(name, result, expected):
    assert _tool_outcome(name, result) == expected


@pytest.mark.parametrize("muted,text_only", [(False, False), (True, False), (False, True)])
def test_tool_result_sound_and_toast(muted, text_only):
    async def run():
        overlay = OverlayController()
        agent = VoiceControlAgent(Settings(mute_sfx=muted), text_only=text_only, overlay=overlay)
        audio = AudioIO(asyncio.get_running_loop())
        for result, outcome, cue in [({"result": "Clicked left"}, "success", sfx.sfx_action_hit),
                                      ({"error": "Refused"}, "failed", sfx.sfx_action_fail)]:
            agent._show_tool_result("click", result, audio)
            assert overlay._events.get_nowait()[::2] == ("result", outcome)
            assert audio._sfx_pcm == (b"" if muted or text_only else cue())
        audio.clear_output()
        agent._show_tool_result("click", {"result": "[DRY RUN] Would click"}, audio)
        assert overlay._events.get_nowait()[2] == "preview"
        assert not audio.has_pending_output()
        agent.safety.trigger_kill_switch()
        agent._show_tool_result("click", {"result": "Clicked left"}, audio)
        assert not audio.has_pending_output() and overlay._events.empty()
    asyncio.run(run())


def test_result_toast_is_compact_and_null_overlay_is_noop():
    overlay = OverlayController()
    overlay.show_result("A\n" + "long result " * 30, "failed")
    kind, text, outcome = overlay._events.get_nowait()
    assert kind == "result" and outcome == "failed"
    assert len(text) <= 58 and "\n" not in text
    null = NullOverlay()
    null.show_result("Done")
    assert null._events.empty()


@pytest.mark.parametrize("stopped", [False, True])
def test_receive_loop_feedback_and_kill_switch(monkeypatch, stopped):
    from unittest.mock import AsyncMock, Mock

    async def run():
        overlay = OverlayController()
        agent = VoiceControlAgent(Settings(), overlay=overlay)
        audio = AudioIO(asyncio.get_running_loop())
        dispatch = Mock(return_value={"result": "Clicked left"})
        monkeypatch.setattr("voice_control.live_agent.dispatch_tool_call", dispatch)
        agent._send_screen_frame = AsyncMock()
        if stopped:
            agent.safety.trigger_kill_switch()
            audio.enqueue_output(sfx.sfx_kill_switch(), sfx=True)

        class Session:
            delivered = False
            send_tool_response = AsyncMock()

            async def receive(self):
                if self.delivered:
                    return
                self.delivered = True
                yield SimpleNamespace(tool_call=SimpleNamespace(function_calls=[
                    SimpleNamespace(name="click", args={"x": 1, "y": 2}, id="click-1")
                ]))
                yield SimpleNamespace(server_content=SimpleNamespace(
                    interrupted=stopped, turn_complete=True,
                    model_turn=SimpleNamespace(parts=[SimpleNamespace(
                        inline_data=SimpleNamespace(data=b"\x01\x00" * 20)
                    )]),
                ))

        session = Session()
        await agent._receive_loop(session, audio)
        session.send_tool_response.assert_awaited_once()
        if stopped:
            dispatch.assert_not_called()
            assert audio._sfx_pcm == sfx.sfx_kill_switch()
            assert not audio._out_chunks and overlay._events.empty()
        else:
            dispatch.assert_called_once()
            assert audio._sfx_pcm == sfx.sfx_action_hit()
            events = list(overlay._events.queue)
            assert any(e[0] == "result" and e[2] == "success" for e in events)
            assert events[-1] == ("status", "idle", "")
    asyncio.run(run())
