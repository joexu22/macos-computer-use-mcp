"""Offline regression tests for stripped-down Open Voice Cursor mechanisms."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from voice_control import actions
from voice_control.a11y import UIElementInfo
from voice_control.actions import MacController, SafetyController
from voice_control.config import Settings
from voice_control.ledger import ActionLedger, ActionState
from voice_control.live_agent import VoiceControlAgent, _tool_outcome
from voice_control.observation import ObservationStore, QuickGuard, WindowStamp
from voice_control.overlay import NullOverlay
from voice_control.planner import compute_frame_diff_pct
from voice_control.safety_gate import (
    ActionRejected,
    ExecutionGate,
    is_blocked_app_name,
    is_blocked_bundle_id,
    is_hard_blocked_shortcut,
)
from voice_control.tools import dispatch_tool_call


# ---------------------------------------------------------------------------
# 1. Revocable ExecutionGate & Drag Release
# ---------------------------------------------------------------------------

def test_stale_epoch_stays_cancelled_even_after_reset_kill_switch():
    safety = SafetyController(confirm_sensitive=False)
    old_epoch = safety.epoch

    safety.trigger_kill_switch()
    assert safety.interrupted

    # A new voice turn resets the legacy stop flag, but advances the epoch!
    safety.reset_kill_switch()
    assert not safety.interrupted
    assert safety.epoch > old_epoch

    ok, msg = safety.check_allowed("click(100, 100)", epoch=old_epoch)
    assert not ok
    assert "superseded" in msg.lower()

    posted = []
    with pytest.raises(ActionRejected) as exc_info:
        safety.gate.post_guarded(old_epoch, lambda: posted.append("click"))
    assert exc_info.value.code == "superseded"
    assert posted == []

    # Current epoch is allowed
    ok_now, _ = safety.check_allowed("click(100, 100)", epoch=safety.epoch)
    assert ok_now


def test_gate_auto_releases_held_drag_on_kill_switch():
    gate = ExecutionGate()
    epoch = gate.epoch
    released = []

    gate.post_guarded(
        epoch,
        lambda: "down",
        drag_state="down",
        release_fn=lambda: released.append("mouse_up"),
    )
    assert gate.is_holding

    # Normal non-drag input is refused while drag is held
    with pytest.raises(ActionRejected) as exc_info:
        gate.post_guarded(epoch, lambda: "click")
    assert exc_info.value.code == "held"

    # Stopping immediately fires release_fn so the mouse button is never stuck down
    gate.advance(stop=True)
    assert not gate.is_holding
    assert released == ["mouse_up"]


def test_gate_close_permanently_blocks_posts():
    gate = ExecutionGate()
    epoch = gate.epoch
    gate.close()
    assert gate.is_stopped
    with pytest.raises(ActionRejected):
        gate.post_guarded(epoch, lambda: "never")


# ---------------------------------------------------------------------------
# 2. Hard-Line Safety Policy
# ---------------------------------------------------------------------------

def test_hard_line_blocked_apps_and_chords():
    assert is_blocked_bundle_id("com.1password.1password")
    assert is_blocked_bundle_id("COM.APPLE.KEYCHAINACCESS")
    assert not is_blocked_bundle_id("com.apple.Safari")

    assert is_blocked_app_name("1Password")
    assert is_blocked_app_name("Keychain Access")
    assert is_blocked_app_name("Script Editor")
    assert not is_blocked_app_name("Safari")

    assert is_hard_blocked_shortcut("q", ["cmd", "shift"])
    assert is_hard_blocked_shortcut("q", ["cmd", "ctrl"])
    assert is_hard_blocked_shortcut("q", ["cmd", "shift", "option"])
    assert not is_hard_blocked_shortcut("q", ["cmd"])

    # Even with confirm_sensitive=False, hard-blocked shortcuts and apps are refused
    ctrl = MacController(SafetyController(confirm_sensitive=False))
    res_key = ctrl.press_key("q", ["cmd", "ctrl"])
    assert res_key.startswith("Refused:")
    assert _tool_outcome("press_key", {"result": res_key}) == "failed"

    res_app = ctrl.open_app("1Password")
    assert res_app.startswith("Refused:")
    assert _tool_outcome("open_app", {"result": res_app}) == "failed"


# ---------------------------------------------------------------------------
# 3. Frame-Bound Observations & QuickGuard
# ---------------------------------------------------------------------------

def _solid_rgb(color: tuple[int, int, int], w: int = 200, h: int = 100) -> np.ndarray:
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :] = color
    return arr


def test_frame_bound_som_does_not_resolve_against_newer_frame():
    store = ObservationStore()
    el_a = UIElementInfo("AXButton", "Save", 200, 300, 60, 24)
    el_b = UIElementInfo("AXButton", "Delete", 800, 900, 60, 24)

    obs1 = store.record(
        logical_width=1000.0,
        logical_height=1000.0,
        encoded_width=200,
        encoded_height=100,
        som_elements={1: el_a},
    )
    obs2 = store.record(
        logical_width=1000.0,
        logical_height=1000.0,
        encoded_width=200,
        encoded_height=100,
        som_elements={1: el_b},
    )

    resolved1, _, err1 = store.resolve_som(1, observation_id=obs1.frame_id)
    assert err1 == "" and resolved1 is not None and resolved1.label == "Save"

    resolved2, _, err2 = store.resolve_som(1, observation_id=obs2.frame_id)
    assert err2 == "" and resolved2 is not None and resolved2.label == "Delete"

    missing, _, err_missing = store.resolve_som(1, observation_id=9999)
    assert missing is None and "expired" in err_missing.lower()


def test_quick_guard_pointer_patch_and_window_checks():
    guard = QuickGuard()
    store = ObservationStore()

    win_safari = WindowStamp(window_id=10, pid=100, x=0, y=0, w=1000, h=1000, layer=0, owner="Safari")
    win_popup = WindowStamp(window_id=99, pid=200, x=400, y=400, w=200, h=200, layer=0, owner="Alert")
    win_own = WindowStamp(window_id=55, pid=999, x=450, y=450, w=100, h=100, layer=3, owner="Python", is_own=True)
    win_1pass = WindowStamp(window_id=77, pid=777, x=0, y=0, w=1000, h=1000, layer=0, owner="1Password")

    base_rgb = _solid_rgb((40, 40, 40))
    obs1 = store.record(
        logical_width=1000.0,
        logical_height=1000.0,
        encoded_width=200,
        encoded_height=100,
        raw_rgb=base_rgb,
        windows=(win_safari,),
    )

    # Unrelated corner changed -> target at (500, 500) is still CLEAR
    corner_changed = base_rgb.copy()
    corner_changed[0:10, 0:10] = (255, 255, 255)
    obs2 = store.record(
        logical_width=1000.0,
        logical_height=1000.0,
        encoded_width=200,
        encoded_height=100,
        raw_rgb=corner_changed,
        windows=(win_safari,),
    )
    v_clear = guard.check_pointer(
        seen=obs1,
        latest=obs2,
        norm_x=500,
        norm_y=500,
        windows_now=(win_safari,),
        bundle_resolver=lambda pid: "com.apple.Safari",
    )
    assert v_clear.ok and v_clear.code == "clear"

    # Target patch changed -> STALE
    target_changed = base_rgb.copy()
    target_changed[40:60, 80:120] = (250, 10, 10)
    obs3 = store.record(
        logical_width=1000.0,
        logical_height=1000.0,
        encoded_width=200,
        encoded_height=100,
        raw_rgb=target_changed,
        windows=(win_safari,),
    )
    v_stale = guard.check_pointer(
        seen=obs1,
        latest=obs3,
        norm_x=500,
        norm_y=500,
        windows_now=(win_safari,),
        bundle_resolver=lambda pid: "com.apple.Safari",
    )
    assert not v_stale.ok and v_stale.code == "stale"

    # Popup appeared over target -> WINDOW_CHANGED
    v_win = guard.check_pointer(
        seen=obs1,
        latest=obs1,
        norm_x=500,
        norm_y=500,
        windows_now=(win_popup, win_safari),
        bundle_resolver=lambda pid: "com.apple.Safari",
    )
    assert not v_win.ok and v_win.code == "window_changed"

    # Own window over target -> OWN_WINDOW
    v_own = guard.check_pointer(
        seen=obs1,
        latest=obs1,
        norm_x=500,
        norm_y=500,
        windows_now=(win_own, win_safari),
        bundle_resolver=lambda pid: "com.apple.Safari",
    )
    assert not v_own.ok and v_own.code == "own_window"

    # Blocked app under target -> BLOCKED_APP
    v_blocked = guard.check_pointer(
        seen=obs1,
        latest=obs1,
        norm_x=500,
        norm_y=500,
        windows_now=(win_1pass,),
        bundle_resolver=lambda pid: "com.1password.1password" if pid == 777 else "",
    )
    assert not v_blocked.ok and v_blocked.code == "blocked_app"


def test_quick_guard_keyboard_focus_and_password_checks():
    guard = QuickGuard()
    store = ObservationStore()
    win_notes = WindowStamp(window_id=10, pid=100, x=0, y=0, w=800, h=600)
    win_dialog = WindowStamp(window_id=20, pid=100, x=200, y=200, w=300, h=200)
    obs = store.record(
        logical_width=1000.0,
        logical_height=1000.0,
        encoded_width=200,
        encoded_height=100,
        frontmost_pid=100,
        frontmost_app="Notes",
        frontmost_bundle_id="com.apple.Notes",
        windows=(win_notes,),
    )

    # Secure input active -> password refusal
    v_pw = guard.check_keyboard(
        seen=obs, frontmost_pid=100, frontmost_bundle_id="com.apple.Notes", secure_input=True
    )
    assert not v_pw.ok and v_pw.code == "password"

    # Another app stole focus -> focus_changed
    v_focus = guard.check_keyboard(
        seen=obs, frontmost_pid=200, frontmost_bundle_id="com.apple.Safari"
    )
    assert not v_focus.ok and v_focus.code == "focus_changed"

    # New dialog opened in same app -> window_changed
    v_dlg = guard.check_keyboard(
        seen=obs,
        frontmost_pid=100,
        frontmost_bundle_id="com.apple.Notes",
        windows_now=(win_dialog, win_notes),
    )
    assert not v_dlg.ok and v_dlg.code == "window_changed"

    # Same app, same windows, no secure input -> clear
    v_ok = guard.check_keyboard(
        seen=obs,
        frontmost_pid=100,
        frontmost_bundle_id="com.apple.Notes",
        windows_now=(win_notes,),
    )
    assert v_ok.ok


# ---------------------------------------------------------------------------
# 4. ActionLedger (Dedup + Bounded Notes)
# ---------------------------------------------------------------------------

def test_ledger_dedup_and_bounded_notes():
    ledger = ActionLedger()
    r1 = ledger.queue("click", call_id="c1", epoch=1, observation_id=1)
    assert ledger.already_executed("c1") is None
    ledger.settle(r1.id, ActionState.SENT)
    assert ledger.already_executed("c1") is r1
    assert ledger.has_sent
    assert "#1 click" in ledger.summary()

    # Notes bounds
    assert ledger.note("short note") == "kept"
    assert ledger.note("x" * 900) == "cut"
    assert ledger.notes_length == len("short note") + ActionLedger.NOTE_LIMIT
    for _ in range(12):
        res = ledger.note("y" * 600)
    assert res == "full"
    assert ledger.rewrite_notes("compact summary") is True
    assert "compact summary" in (ledger.notes_block() or "")


# ---------------------------------------------------------------------------
# 5. Batch Failure & Epoch Cancellation in Live Loops
# ---------------------------------------------------------------------------

def test_bidi_batch_cancels_remaining_calls_after_first_failure(monkeypatch):
    async def run():
        agent = VoiceControlAgent(Settings(), text_only=True, overlay=NullOverlay())
        agent._send_screen_frame = AsyncMock()
        calls_seen = []

        def fake_dispatch(ctrl, name, args, **kwargs):
            calls_seen.append(name)
            if name == "click":
                return {"result": "Refused: another window appeared at the target."}
            return {"result": "Typed text."}

        monkeypatch.setattr("voice_control.live_agent.dispatch_tool_call", fake_dispatch)

        class Session:
            delivered = False
            send_tool_response = AsyncMock()

            async def receive(self):
                if self.delivered:
                    return
                self.delivered = True
                yield SimpleNamespace(
                    tool_call=SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(name="click", args={"x": 500, "y": 500}, id="call-1"),
                            SimpleNamespace(name="type_text", args={"text": "secret"}, id="call-2"),
                        ]
                    )
                )

        session = Session()
        await agent._receive_loop(session, None)

        # Call #2 must NEVER have been dispatched because call #1 was refused!
        assert calls_seen == ["click"]
        session.send_tool_response.assert_awaited_once()
        responses = session.send_tool_response.call_args.kwargs["function_responses"]
        assert len(responses) == 2
        assert responses[0].id == "call-1"
        assert responses[1].id == "call-2"
        assert "skipped" in responses[1].response["error"].lower()
        assert agent.ledger.count(ActionState.REFUSED) == 1
        assert agent.ledger.count(ActionState.CANCELLED) == 1

    asyncio.run(run())


def test_interactions_worker_skips_stale_epoch_and_dedups_call_id(monkeypatch):
    async def run():
        agent = VoiceControlAgent(Settings(), text_only=True, overlay=NullOverlay())
        agent._send_interactions_screen_frame = AsyncMock()
        dispatched = []

        def fake_dispatch(ctrl, name, args, **kwargs):
            dispatched.append((name, kwargs.get("epoch")))
            return {"result": f"Ran {name}"}

        monkeypatch.setattr("voice_control.live_agent.dispatch_tool_call", fake_dispatch)

        sent_events = []

        class FakeSession:
            async def send(self, payload):
                sent_events.append(payload)

        tool_queue: asyncio.Queue = asyncio.Queue()
        old_epoch = agent.safety.epoch
        # Queue a call from old_epoch, then advance turn (simulating new PTT/interruption)
        await tool_queue.put(("c-old", "click", {"x": 10, "y": 10}, old_epoch, 1))
        new_epoch = agent.safety.advance_turn()
        # Queue a valid call from new_epoch, plus a duplicate of the same call_id
        await tool_queue.put(("c-new", "click", {"x": 20, "y": 20}, new_epoch, 2))
        await tool_queue.put(("c-new", "click", {"x": 20, "y": 20}, new_epoch, 2))

        worker = asyncio.create_task(
            agent._interactions_tool_worker(FakeSession(), None, tool_queue)
        )
        while len(sent_events) < 3:
            await asyncio.sleep(0.01)
        agent.request_stop()
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker

        # Only the first delivery of c-new should actually execute!
        assert dispatched == [("click", new_epoch)]
        assert sent_events[0]["call_id"] == "c-old"
        assert sent_events[0]["is_error"] is True
        assert "superseded" in sent_events[0]["result"]["error"].lower()
        assert sent_events[1]["call_id"] == "c-new"
        assert sent_events[1]["is_error"] is False
        assert sent_events[2]["call_id"] == "c-new"
        assert "duplicate" in sent_events[2]["result"]["result"].lower()

    asyncio.run(run())


def test_interactions_worker_allows_recovery_call_after_failure_in_same_epoch(monkeypatch):
    async def run():
        import time

        agent = VoiceControlAgent(Settings(), text_only=True, overlay=NullOverlay())
        agent._send_interactions_screen_frame = AsyncMock()
        dispatched = []

        def fake_dispatch(ctrl, name, args, **kwargs):
            dispatched.append(name)
            if name == "browser_navigate":
                return {"result": "Failed to navigate Safari"}
            return {"result": f"Ran {name}"}

        monkeypatch.setattr("voice_control.live_agent.dispatch_tool_call", fake_dispatch)

        sent_events = []

        class FakeSession:
            async def send(self, payload):
                sent_events.append(payload)

        tool_queue: asyncio.Queue = asyncio.Queue()
        epoch = agent.safety.epoch
        t0 = time.monotonic()
        # Burst of two calls enqueued together before failure
        await tool_queue.put(("c1", "browser_navigate", {"url": "https://x.com"}, epoch, 1, t0))
        await tool_queue.put(("c2", "type_text", {"text": "skip me"}, epoch, 1, t0))

        worker = asyncio.create_task(
            agent._interactions_tool_worker(FakeSession(), None, tool_queue)
        )
        while len(sent_events) < 2:
            await asyncio.sleep(0.01)

        # Now model receives the error and sends a fallback call in the SAME epoch (open-mic mode)
        await tool_queue.put(("c3", "open_url", {"url": "https://x.com"}, epoch, 1, time.monotonic()))
        while len(sent_events) < 3:
            await asyncio.sleep(0.01)

        agent.request_stop()
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker

        assert dispatched == ["browser_navigate", "open_url"]
        assert sent_events[0]["is_error"] is True
        assert sent_events[1]["is_error"] is True
        assert "skipped" in sent_events[1]["result"]["error"].lower()
        assert sent_events[2]["call_id"] == "c3"
        assert sent_events[2]["is_error"] is False

    asyncio.run(run())


def test_planner_raw_rgb_diff_ignores_overlay_noise():
    a = _solid_rgb((100, 100, 100))
    b = _solid_rgb((100, 100, 100))
    assert compute_frame_diff_pct(a, b) == 0.0
    c = _solid_rgb((200, 200, 200))
    assert compute_frame_diff_pct(a, c) > 30.0


# ---------------------------------------------------------------------------
# 6. Keychain Store, Compatibility Matrix & Onboarding Helpers
# ---------------------------------------------------------------------------

def test_model_compatibility_matrix_and_thinking_clamping():
    from voice_control.keystore import clamp_thinking_level, get_model_profile

    duplex = get_model_profile("gemini-live-duplex-1")
    assert duplex.transport == "interactions"
    assert duplex.supports_open_mic_duplex is True
    assert duplex.supports_text_only is False
    assert clamp_thinking_level("gemini-live-duplex-1", "minimal") == "low"
    assert clamp_thinking_level("gemini-live-duplex-1", "high") == "high"

    live1 = get_model_profile("gemini-live-1")
    assert live1.supports_text_only is True
    assert clamp_thinking_level("gemini-live-1", "minimal") == "minimal"

    bidi = get_model_profile("gemini-4-live")
    assert bidi.transport == "bidi"
    assert bidi.thinking_levels == ()
    assert bidi.supports_voice_picker is False


def test_preferences_roundtrip_strips_secrets(tmp_path):
    from voice_control.keystore import load_preferences, save_preferences

    prefs_file = tmp_path / "settings.json"
    ok = save_preferences(
        {
            "model": "gemini-live-1",
            "thinking_level": "medium",
            "voice_name": "Puck",
            "hands_free": True,
            "dry_run": True,
            "api_key": "SHOULD_NEVER_BE_WRITTEN",
        },
        path=prefs_file,
    )
    assert ok
    loaded = load_preferences(path=prefs_file)
    assert loaded["model"] == "gemini-live-1"
    assert loaded["thinking_level"] == "medium"
    assert loaded["voice_name"] == "Puck"
    assert loaded["hands_free"] is True
    assert loaded["dry_run"] is True
    assert "api_key" not in loaded
    assert "SHOULD_NEVER_BE_WRITTEN" not in prefs_file.read_text(encoding="utf-8")


def test_keychain_crud_and_settings_precedence(monkeypatch):
    from voice_control import keystore

    stored: dict[tuple[str, str], str] = {}

    def fake_run(cmd, **kwargs):
        action = cmd[1]
        svc = cmd[cmd.index("-s") + 1]
        acc = cmd[cmd.index("-a") + 1]
        if action == "add-generic-password":
            val = cmd[cmd.index("-w") + 1]
            stored[(svc, acc)] = val
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if action == "find-generic-password":
            if (svc, acc) in stored:
                return SimpleNamespace(returncode=0, stdout=stored[(svc, acc)] + "\n", stderr="")
            return SimpleNamespace(returncode=44, stdout="", stderr="not found")
        if action == "delete-generic-password":
            stored.pop((svc, acc), None)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unknown")

    monkeypatch.setattr(keystore.subprocess, "run", fake_run)
    monkeypatch.setenv("GEMINI_API_KEY", "env-key-123")

    assert keystore.load_keychain_api_key() is None
    assert keystore.save_keychain_api_key("kc-key-999") is True
    assert keystore.load_keychain_api_key() == "kc-key-999"

    # Keychain key wins over env when use_keychain=True, and CLI overrides prefs
    s = Settings.from_env(
        model="gemini-live-1",
        prefs={"model": "gemini-4-live", "voice_name": "Kore", "mute_sfx": True},
        mute_sfx=None,
        use_keychain=True,
    )
    assert s.api_key == "kc-key-999"
    assert s.model == "gemini-live-1"
    assert s.voice_name == "Kore"
    assert s.mute_sfx is True

    keystore.delete_keychain_api_key()
    assert keystore.load_keychain_api_key() is None
    s2 = Settings.from_env(use_keychain=True)
    assert s2.api_key == "env-key-123"


def test_onboarding_permission_urls_and_checks():
    from voice_control.onboarding import SETTINGS_URLS, check_macos_permissions

    assert set(SETTINGS_URLS.keys()) == {"screen_recording", "accessibility", "microphone"}
    perms = check_macos_permissions()
    assert set(perms.keys()) == {"screen_recording", "accessibility", "microphone"}
    assert all(isinstance(v, bool) for v in perms.values())


# ---------------------------------------------------------------------------
# 7. Full Local & Remote Mac Execution Tools (voice + server.py)
# ---------------------------------------------------------------------------

def test_voice_mac_exec_applescript_and_manage_windows():
    from voice_control.tools import build_computer_use_tools, build_interactions_tools

    names = {d.name for d in build_computer_use_tools().function_declarations}
    assert {"manage_windows", "run_applescript", "mac_exec"}.issubset(names)
    inter_names = {d["name"] for d in build_interactions_tools()}
    assert {"manage_windows", "run_applescript", "mac_exec"}.issubset(inter_names)

    # Live safe execution (shell + python + applescript return)
    ctrl = MacController(SafetyController(dry_run=False, confirm_sensitive=False))
    res_sh = dispatch_tool_call(ctrl, "mac_exec", {"command": "echo full_mac_ok", "mode": "shell"})
    assert "Exit 0:" in res_sh["result"] and "full_mac_ok" in res_sh["result"]
    assert _tool_outcome("mac_exec", res_sh) == "success"

    res_py = dispatch_tool_call(ctrl, "mac_exec", {"command": "print(6 * 7)", "mode": "python"})
    assert "Exit 0:" in res_py["result"] and "42" in res_py["result"]

    res_as = dispatch_tool_call(ctrl, "run_applescript", {"script": 'return "as_ok"'})
    assert res_as["result"] == "as_ok"

    # Dry-run for window management so tests never minimize the user's windows
    dry_ctrl = MacController(SafetyController(dry_run=True, confirm_sensitive=False))
    res_win = dispatch_tool_call(dry_ctrl, "manage_windows", {"action": "minimize_all"})
    assert res_win["result"].startswith("[DRY RUN]")


def test_remote_mcp_server_full_execution_tools(tmp_path):
    import importlib.util
    from pathlib import Path

    server_path = Path(__file__).resolve().parents[2] / "server.py"
    spec = importlib.util.spec_from_file_location("macos_mcp_server", server_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    tool_names = {t["name"] for t in mod.TOOLS}
    assert {"mac_exec", "manage_windows", "open_app", "read_file", "write_file"}.issubset(tool_names)

    # Test mac_exec shell & python via MCP JSON-RPC dispatch
    r_sh = mod.dispatch({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "mac_exec", "arguments": {"command": "echo mcp_ok", "mode": "shell"}},
    })
    assert "mcp_ok" in r_sh["result"]["content"][0]["text"]
    assert not r_sh["result"].get("isError")

    r_py = mod.dispatch({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "mac_exec", "arguments": {"command": "print(100 + 23)", "mode": "python"}},
    })
    assert "123" in r_py["result"]["content"][0]["text"]

    # Test remote write_file & read_file
    f = tmp_path / "remote_test.txt"
    r_w = mod.dispatch({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "write_file", "arguments": {"path": str(f), "content": "hello macbook"}},
    })
    assert not r_w["result"].get("isError")
    r_r = mod.dispatch({
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "read_file", "arguments": {"path": str(f)}},
    })
    assert r_r["result"]["content"][0]["text"] == "hello macbook"


# ---------------------------------------------------------------------------
# 8. DeepSeek V4 Pro / Flash Integration
# ---------------------------------------------------------------------------

def test_deepseek_executor_tool_calling_loop_and_brain2_wiring():
    from voice_control.config import is_deepseek_model
    from voice_control.deepseek_agent import DeepSeekExecutor
    from voice_control.keystore import get_model_profile
    from voice_control.tools import build_openai_tools

    assert is_deepseek_model("deepseek-v4-pro") is True
    assert is_deepseek_model("deepseek-flash") is True
    assert is_deepseek_model("gemini-live-duplex-1") is False

    prof = get_model_profile("deepseek-v4-pro")
    assert prof.transport == "deepseek"
    assert len(build_openai_tools()) == 24

    # Mock a 2-step DeepSeek tool-calling turn: tool call -> final answer
    ctrl = MacController(SafetyController(dry_run=False, confirm_sensitive=False))
    turns = iter([
        {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "call_ds_1",
                        "type": "function",
                        "function": {
                            "name": "mac_exec",
                            "arguments": '{"command": "echo ds_v4_ok", "mode": "shell"}',
                        },
                    }],
                }
            }]
        },
        {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "Shell returned ds_v4_ok.",
                }
            }]
        },
    ])

    executor = DeepSeekExecutor(
        api_key="test-ds-key",
        controller=ctrl,
        model="deepseek-v4-pro",
        chat_fn=lambda *a, **kw: next(turns),
    )
    out = executor.execute_task("run echo ds_v4_ok")
    assert out.startswith("Verified done:")
    assert "ds_v4_ok" in out
    assert executor.ledger.count(ActionState.SENT) == 1

    # Verify VoiceControlAgent wires DeepSeekExecutor as Brain 2 when planner_model is DeepSeek
    agent = VoiceControlAgent(
        Settings(
            api_key="gemini-key",
            deepseek_api_key="ds-key",
            two_brain=True,
            planner_model="deepseek-v4-pro",
        ),
        text_only=True,
        overlay=NullOverlay(),
    )
    assert isinstance(agent.planner, DeepSeekExecutor)
    assert agent.planner.model == "deepseek-v4-pro"


# ---------------------------------------------------------------------------
# 9. Echo Gate, Double-Check Gate & Pivot Chain-of-Progress
# ---------------------------------------------------------------------------

def test_duplex_continuous_mic_echo_gate_blocks_speaker_feedback():
    from voice_control.audio import AudioIO

    async def run():
        loop = asyncio.get_running_loop()
        audio = AudioIO(loop, chunk_ms=40, continuous_mic=True, echo_tail_s=0.5)
        loud = b"\x20\x05" * 640

        # Speaker active -> continuous_mic streams silence keepalive, NOT speaker echo
        audio.enqueue_output(b"\x10\x00" * 480)
        audio._input_callback(loud, 640, None, None)
        await asyncio.sleep(0.02)
        chunk1 = audio.mic_queue.get_nowait()
        assert len(chunk1) == len(loud)
        assert chunk1 == bytes(len(loud))

        # Manual PTT overrides echo gate for instant barge-in
        audio.set_recording(True)
        audio._input_callback(loud, 640, None, None)
        await asyncio.sleep(0.02)
        chunk2 = audio.mic_queue.get_nowait()
        assert chunk2 == loud
        audio.set_recording(False)

        # Speaker cleared -> continuous_mic resumes live audio immediately
        audio.clear_output()
        audio._input_callback(loud, 640, None, None)
        await asyncio.sleep(0.02)
        chunk3 = audio.mic_queue.get_nowait()
        assert chunk3 == loud

    asyncio.run(run())


def test_deepseek_double_check_and_pivot_chain_of_progress(monkeypatch):
    from voice_control.deepseek_agent import DeepSeekExecutor

    ctrl = MacController(SafetyController(dry_run=False, confirm_sensitive=False, full_access=True))
    monkeypatch.setattr(
        "voice_control.deepseek_agent.dispatch_tool_call",
        lambda c, name, args, **kw: (
            {"result": "PARTIAL: Hid apps. Still visible:\n- Finder: Recents"}
            if name == "manage_windows"
            else {"result": "AppleScript executed successfully."}
        ),
    )

    seen_prompts: list[list[dict]] = []
    # Turn 1: calls manage_windows (returns PARTIAL)
    # Turn 2: tries to finish prematurely -> intercepted by [DOUBLE-CHECK REQUIRED]!
    # Turn 3: pivots and calls run_applescript to collapse Finder
    # Turn 4: finishes cleanly
    responses = iter([
        {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "reasoning_content": "First hide all apps via manage_windows.",
                    "content": "",
                    "tool_calls": [{
                        "id": "tc_1",
                        "type": "function",
                        "function": {"name": "manage_windows", "arguments": '{"action": "minimize_all"}'},
                    }],
                }
            }]
        },
        {
            "choices": [{
                "message": {"role": "assistant", "content": "All windows are minimized."}
            }]
        },
        {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "reasoning_content": "Double-check shows Finder still visible; collapsing Finder windows.",
                    "content": "",
                    "tool_calls": [{
                        "id": "tc_2",
                        "type": "function",
                        "function": {
                            "name": "run_applescript",
                            "arguments": '{"script": "tell application \\"Finder\\" to set collapsed of every window to true"}',
                        },
                    }],
                }
            }]
        },
        {
            "choices": [{
                "message": {"role": "assistant", "content": "Verified: Finder collapsed and all windows hidden."}
            }]
        },
    ])

    def fake_chat(messages, **kw):
        seen_prompts.append([dict(m) for m in messages])
        return next(responses)

    executor = DeepSeekExecutor(
        api_key="test-key",
        controller=ctrl,
        model="deepseek-v4-pro",
        chat_fn=fake_chat,
    )
    out = executor.execute_task("minimize everything")
    assert out.startswith("Verified done:")
    assert "Finder collapsed" in out
    # Confirm double-check prompt was actually injected on Turn 3!
    assert len(seen_prompts) == 4
    assert any("[DOUBLE-CHECK REQUIRED]" in str(m.get("content", "")) for m in seen_prompts[2])


def test_partial_outcome_and_clickthrough_overlay_exclusion():
    assert _tool_outcome("manage_windows", {"result": "PARTIAL: Still visible: Finder"}) == "failed"
    assert _tool_outcome("manage_windows", {"result": "VERIFIED: All windows minimized/hidden"}) == "success"
    assert _tool_outcome("open_app", {"result": "PARTIAL: Launched 'Terminal', no window yet"}) == "failed"
    assert _tool_outcome("open_app", {"result": "VERIFIED: Opened 'Terminal' (active_app='Terminal')"}) == "success"


def test_quit_hotkey_chord_and_overlay_menu_actions(monkeypatch):
    from voice_control import hotkeys
    from voice_control.overlay import OverlayController

    events: list[str] = []
    mgr = hotkeys.HotkeyManager(
        on_ptt_start=lambda: events.append("start"),
        on_ptt_end=lambda: events.append("end"),
        on_kill_switch=lambda: events.append("kill"),
        on_toggle_persistent=lambda: events.append("toggle"),
        on_quit=lambda: events.append("quit"),
    )
    combo = {hotkeys.VK_LEFT_CONTROL, hotkeys.VK_LEFT_OPTION, hotkeys.VK_LEFT_COMMAND}
    quit_chord = combo | {hotkeys.VK_Q}
    states = [set(), combo, quit_chord, quit_chord, set()]
    idx = 0

    def advance(_):
        nonlocal idx
        idx += 1
        if idx == len(states):
            mgr._stop_event.set()

    monkeypatch.setattr(hotkeys, "_is_key_down", lambda k: k in states[idx])
    monkeypatch.setattr(hotkeys.time, "sleep", advance)
    mgr._poll_loop()

    # Upgrading PTT to Ctrl+Opt+Cmd+Q fires quit ONCE and does NOT submit an end turn
    assert events == ["start", "quit"]
    assert not mgr.ptt_active

    # OverlayController registers menu actions cleanly
    ov = OverlayController()
    called = []
    ov.register_actions(
        on_toggle_persistent=lambda: called.append("toggle"),
        on_kill_switch=lambda: called.append("kill"),
        on_quit=lambda: called.append("quit"),
    )
    ov._on_toggle_persistent()
    ov._on_kill_switch()
    ov._on_quit()
    assert called == ["toggle", "kill", "quit"]





