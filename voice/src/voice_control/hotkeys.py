"""Global macOS hotkey monitor using Quartz hardware key state (immune to stuck keys)."""

from __future__ import annotations

import threading
import time
from typing import Callable

import Quartz


VK_Q = 12
VK_SPACE = 49
VK_ESCAPE = 53
VK_RIGHT_COMMAND = 54
VK_LEFT_COMMAND = 55
VK_LEFT_OPTION = 58
VK_LEFT_CONTROL = 59
VK_RIGHT_OPTION = 61
VK_RIGHT_CONTROL = 62


def _is_key_down(keycode: int) -> bool:
    return bool(
        Quartz.CGEventSourceKeyState(
            Quartz.kCGEventSourceStateCombinedSessionState, keycode
        )
    )


class HotkeyManager:
    """Monitors PTT, Control+Option+Command+Space (persistent), Control+Option+Command+Q (quit), and double-Esc."""

    def __init__(
        self,
        *,
        on_ptt_start: Callable[[], None],
        on_ptt_end: Callable[[], None],
        on_kill_switch: Callable[[], None],
        on_toggle_persistent: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        double_esc_window_s: float = 0.45,
        poll_interval_s: float = 0.02,
    ) -> None:
        self._on_ptt_start = on_ptt_start
        self._on_ptt_end = on_ptt_end
        self._on_kill_switch = on_kill_switch
        self._on_toggle_persistent = on_toggle_persistent
        self._on_quit = on_quit
        self._double_esc_window_s = double_esc_window_s
        self._poll_interval_s = poll_interval_s

        self._stop_event = threading.Event()
        self._ptt_active = False
        self._thread: threading.Thread | None = None

    @property
    def ptt_active(self) -> bool:
        return self._ptt_active

    def start(self) -> None:
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="hotkeys")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
            self._thread = None

    def _poll_loop(self) -> None:
        prev_esc = False
        last_esc_press = 0.0
        prev_persistent = False
        prev_quit = False
        suppress_ptt = False

        while not self._stop_event.is_set():
            ctrl_down = _is_key_down(VK_LEFT_CONTROL) or _is_key_down(VK_RIGHT_CONTROL)
            opt_down = _is_key_down(VK_LEFT_OPTION) or _is_key_down(VK_RIGHT_OPTION)
            cmd_down = _is_key_down(VK_LEFT_COMMAND) or _is_key_down(VK_RIGHT_COMMAND)
            esc_down = _is_key_down(VK_ESCAPE)
            space_down = _is_key_down(VK_SPACE)
            q_down = _is_key_down(VK_Q)

            combo_down = ctrl_down and opt_down and cmd_down
            quit_down = combo_down and q_down and self._on_quit is not None
            persistent_down = combo_down and space_down and self._on_toggle_persistent is not None
            if not combo_down:
                suppress_ptt = False
            if quit_down:
                self._ptt_active = False
                suppress_ptt = True
                if not prev_quit:
                    self._on_quit()
            elif persistent_down:
                # Upgrading PTT to a toggle cancels it without submitting a turn.
                # The toggle callback also stops the caller's manual recording.
                self._ptt_active = False
                suppress_ptt = True
                if not prev_persistent:
                    self._on_toggle_persistent()
            elif combo_down and not suppress_ptt and not self._ptt_active:
                self._ptt_active = True
                self._on_ptt_start()
            elif not combo_down and self._ptt_active:
                self._ptt_active = False
                self._on_ptt_end()
            prev_quit = quit_down
            prev_persistent = persistent_down

            # Detect rising edge of Esc for double-tap kill switch
            if esc_down and not prev_esc:
                now = time.monotonic()
                if now - last_esc_press <= self._double_esc_window_s:
                    last_esc_press = 0.0
                    self._on_kill_switch()
                else:
                    last_esc_press = now
            prev_esc = esc_down

            time.sleep(self._poll_interval_s)
