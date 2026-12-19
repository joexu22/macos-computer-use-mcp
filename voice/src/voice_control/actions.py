"""Native macOS computer-use actions via Quartz CGEvent + safety guardrails."""

from __future__ import annotations

from contextlib import contextmanager
import subprocess
import threading
import time
from typing import Callable, Iterable, Iterator

import Quartz

from .a11y import get_som_element, list_som_ids
from .observation import (
    ObservationStore,
    QuickGuard,
    frontmost_app_info,
    snapshot_windows,
)
from .safety_gate import (
    ActionRejected,
    ExecutionGate,
    is_blocked_app_name,
    is_hard_blocked_shortcut,
    is_secure_input_enabled,
)
from .screen import get_logical_screen_size, norm_to_logical


# macOS US-ANSI virtual keycodes
KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16,
    "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24,
    "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32,
    "[": 33, "i": 34, "p": 35, "return": 36, "enter": 36, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46,
    ".": 47, "tab": 48, "space": 49, "`": 50, "backspace": 51, "delete": 51,
    "escape": 53, "esc": 53,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "forward_delete": 117, "home": 115, "end": 119,
    "page_up": 116, "page_down": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
}

MODIFIER_FLAGS: dict[str, int] = {
    "cmd": Quartz.kCGEventFlagMaskCommand,
    "command": Quartz.kCGEventFlagMaskCommand,
    "meta": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "alt": Quartz.kCGEventFlagMaskAlternate,
    "opt": Quartz.kCGEventFlagMaskAlternate,
    "option": Quartz.kCGEventFlagMaskAlternate,
    "ctrl": Quartz.kCGEventFlagMaskControl,
    "control": Quartz.kCGEventFlagMaskControl,
}

SENSITIVE_COMBOS: set[tuple[str, frozenset[str]]] = {
    ("q", frozenset({"cmd"})),
    ("backspace", frozenset({"cmd"})),
    ("delete", frozenset({"cmd"})),
    ("backspace", frozenset({"cmd", "shift"})),
    ("delete", frozenset({"cmd", "shift"})),
    ("escape", frozenset({"cmd", "alt"})),
}

SENSITIVE_SHELL_PATTERNS: tuple[str, ...] = (
    "rm ",
    "rm\t",
    "sudo ",
    "mkfs",
    "dd ",
    "shutdown",
    "reboot",
    "git reset --hard",
    "git push --force",
    "git push -f",
    "chmod -r",
    "chown -r",
    "kill -9",
    "killall",
    "pkill",
    "> /dev/",
)


def is_sensitive_shell_command(command: str) -> bool:
    low = f" {command.strip().lower()} "
    return any(pat in low for pat in SENSITIVE_SHELL_PATTERNS)


def _canonical_modifier(mod: str) -> str:
    m = mod.strip().lower()
    if m in ("cmd", "command", "meta"):
        return "cmd"
    if m in ("alt", "opt", "option"):
        return "alt"
    if m in ("ctrl", "control"):
        return "ctrl"
    if m == "shift":
        return "shift"
    return m


def is_sensitive_shortcut(key: str, modifiers: Iterable[str]) -> bool:
    norm_key = key.strip().lower()
    if norm_key == "esc":
        norm_key = "escape"
    norm_mods = frozenset(_canonical_modifier(m) for m in modifiers if m.strip())
    return (norm_key, norm_mods) in SENSITIVE_COMBOS


class SafetyController:
    """Manages kill-switch state, revocable execution gate, dry-run mode, and sensitive confirmations."""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        confirm_sensitive: bool = True,
        full_access: bool = False,
        gate: ExecutionGate | None = None,
    ) -> None:
        self.dry_run = dry_run
        self.full_access = full_access
        self.confirm_sensitive = False if full_access else confirm_sensitive
        self.gate = gate if gate is not None else ExecutionGate()

    @property
    def interrupted(self) -> bool:
        return self.gate.is_stopped

    @property
    def epoch(self) -> int:
        return self.gate.epoch

    def advance_turn(self) -> int:
        """Advance execution epoch for a new user turn without setting kill-switch stopped state."""
        return self.gate.advance(stop=False)

    def trigger_kill_switch(self) -> None:
        self.gate.advance(stop=True)

    def reset_kill_switch(self) -> None:
        self.gate.resume()

    def check_allowed(
        self,
        description: str,
        *,
        sensitive: bool = False,
        epoch: int | None = None,
    ) -> tuple[bool, str]:
        if self.interrupted:
            return False, "Action aborted: kill switch is active (start a new voice turn to resume)."
        if epoch is not None and not self.gate.is_current(epoch):
            return False, "Action cancelled: superseded by a newer turn."
        if self.dry_run:
            return False, f"[DRY RUN] Would execute: {description}"
        if sensitive and self.confirm_sensitive:
            print(f"\n⚠️  Sensitive action requested: {description}")
            try:
                ans = input("Allow this action? [y/N]: ").strip().lower()
            except EOFError:
                ans = "n"
            if ans not in ("y", "yes"):
                return False, f"User declined sensitive action: {description}"
        return True, "ok"


BROWSERS: set[str] = {
    "Safari",
    "Google Chrome",
    "Arc",
    "Brave Browser",
    "Firefox",
    "Microsoft Edge",
    "Orion",
    "Chromium",
}


class MacController:
    """Executes mouse, keyboard, and app actions on macOS."""

    def __init__(
        self,
        safety: SafetyController,
        on_visual_cue: Callable[[float, float, str, float], None] | None = None,
        *,
        observation_store: ObservationStore | None = None,
        guard: QuickGuard | None = None,
    ) -> None:
        self.safety = safety
        self._on_visual_cue = on_visual_cue
        self.observation_store = observation_store
        self.guard = guard
        self._ctx = threading.local()

    @contextmanager
    def execution_context(
        self, *, epoch: int | None = None, observation_id: int | None = None
    ) -> Iterator[None]:
        prev_epoch = getattr(self._ctx, "epoch", None)
        prev_obs = getattr(self._ctx, "observation_id", None)
        self._ctx.epoch = epoch
        self._ctx.observation_id = observation_id
        try:
            yield
        finally:
            self._ctx.epoch = prev_epoch
            self._ctx.observation_id = prev_obs

    def _current_epoch(self) -> int | None:
        return getattr(self._ctx, "epoch", None)

    def _current_observation_id(self) -> int | None:
        return getattr(self._ctx, "observation_id", None)

    def _check_pointer_guard(self, x: float, y: float) -> str | None:
        if self.safety.full_access or self.guard is None or self.observation_store is None:
            return None
        seen = self.observation_store.get(self._current_observation_id())
        if seen is None:
            return None
        latest = self.observation_store.latest()
        verdict = self.guard.check_pointer(
            seen=seen,
            latest=latest,
            norm_x=x,
            norm_y=y,
            windows_now=snapshot_windows(),
        )
        return None if verdict.ok else verdict.message

    def _check_keyboard_guard(self) -> str | None:
        if self.safety.full_access or self.guard is None:
            return None
        seen = (
            self.observation_store.get(self._current_observation_id())
            if self.observation_store is not None
            else None
        )
        f_pid, _, f_bundle = frontmost_app_info()
        verdict = self.guard.check_keyboard(
            seen=seen,
            frontmost_pid=f_pid,
            frontmost_bundle_id=f_bundle,
            windows_now=snapshot_windows(),
            secure_input=is_secure_input_enabled(),
        )
        return None if verdict.ok else verdict.message

    def _emit_cue(self, x: float, y: float, label: str = "", duration: float = 1.2) -> None:
        if self._on_visual_cue is not None:
            try:
                self._on_visual_cue(x, y, label, duration)
            except Exception:
                pass

    def highlight(self, x: float, y: float, label: str = "", duration: float = 2.5) -> str:
        """Draw a glowing click-through target ring + optional label on screen."""
        dur = max(0.5, min(8.0, float(duration)))
        ok, msg = self.safety.check_allowed(
            f"highlight({x:.0f}, {y:.0f}, label={label!r}, duration={dur:.1f}s)"
        )
        if not ok:
            return msg
        self._emit_cue(x, y, label or "Here", dur)
        return f"Highlighted ({x:.0f}, {y:.0f}) with label {label!r} for {dur:.1f}s."

    def list_windows(self) -> str:
        """List visible on-screen windows with app name, title, and normalized 0..1000 bounds."""
        sw, sh = get_logical_screen_size()
        opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        win_list = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
        lines: list[str] = []
        for w in win_list:
            layer = w.get("kCGWindowLayer", 0)
            if layer != 0:
                continue
            owner = str(w.get("kCGWindowOwnerName", "") or "")
            title = str(w.get("kCGWindowName", "") or "")
            bounds = w.get("kCGWindowBounds") or {}
            bw = float(bounds.get("Width", 0))
            bh = float(bounds.get("Height", 0))
            if bw < 60 or bh < 40:
                continue
            bx = float(bounds.get("X", 0))
            by = float(bounds.get("Y", 0))
            nx = int(round((bx / max(1.0, sw)) * 1000))
            ny = int(round((by / max(1.0, sh)) * 1000))
            nw = int(round((bw / max(1.0, sw)) * 1000))
            nh = int(round((bh / max(1.0, sh)) * 1000))
            label = f"{owner}: {title}" if title else owner
            lines.append(f"- {label} [x={nx}, y={ny}, w={nw}, h={nh}]")
            if len(lines) >= 15:
                break
        return "\n".join(lines) if lines else "No visible windows found."

    def _glide_mouse(self, px: float, py: float, duration: float = 0.07) -> bool:
        """Ease out from the live cursor at ~120 Hz; False means stopped before arrival."""
        epoch = self._current_epoch()
        if not self.safety.gate.is_current(epoch):
            return False
        origin = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        started = time.monotonic()
        while True:
            if not self.safety.gate.is_current(epoch):
                return False
            t = min(1.0, (time.monotonic() - started) / duration) if duration > 0 else 1.0
            eased = 1.0 - (1.0 - t) ** 3
            point = (origin.x + (px - origin.x) * eased, origin.y + (py - origin.y) * eased)
            event = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventMouseMoved, point, Quartz.kCGMouseButtonLeft
            )
            try:
                self.safety.gate.post_guarded(
                    epoch, lambda ev=event: Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
                )
            except ActionRejected:
                return False
            if t >= 1.0:
                return self.safety.gate.is_current(epoch)
            time.sleep(min(1.0 / 120.0, max(0.0, duration - (time.monotonic() - started))))

    def move_mouse(self, x: float, y: float) -> str:
        epoch = self._current_epoch()
        px, py = norm_to_logical(x, y)
        ok, msg = self.safety.check_allowed(
            f"move_mouse({x:.0f}, {y:.0f}) -> ({px:.0f}, {py:.0f})", epoch=epoch
        )
        if not ok:
            return msg
        if not self._glide_mouse(px, py):
            return "Move interrupted by kill switch."
        self._emit_cue(x, y, "", 0.8)
        return f"Moved cursor to ({x:.0f}, {y:.0f})."

    def click(self, x: float, y: float, button: str = "left", clicks: int = 1) -> str:
        epoch = self._current_epoch()
        btn = button.strip().lower()
        clicks = max(1, min(3, int(clicks)))
        px, py = norm_to_logical(x, y)
        ok, msg = self.safety.check_allowed(
            f"click({btn}, clicks={clicks}, x={x:.0f}, y={y:.0f}) -> ({px:.0f}, {py:.0f})",
            epoch=epoch,
        )
        if not ok:
            return msg

        refusal = self._check_pointer_guard(x, y)
        if refusal is not None:
            return refusal

        if btn == "right":
            down_t, up_t, cg_btn = (
                Quartz.kCGEventRightMouseDown,
                Quartz.kCGEventRightMouseUp,
                Quartz.kCGMouseButtonRight,
            )
        else:
            down_t, up_t, cg_btn = (
                Quartz.kCGEventLeftMouseDown,
                Quartz.kCGEventLeftMouseUp,
                Quartz.kCGMouseButtonLeft,
            )

        if not self._glide_mouse(px, py):
            return "Click interrupted by kill switch."

        for count in range(1, clicks + 1):
            if not self.safety.gate.is_current(epoch):
                return "Click interrupted by kill switch."
            down = Quartz.CGEventCreateMouseEvent(None, down_t, (px, py), cg_btn)
            up = Quartz.CGEventCreateMouseEvent(None, up_t, (px, py), cg_btn)
            Quartz.CGEventSetIntegerValueField(down, Quartz.kCGMouseEventClickState, count)
            Quartz.CGEventSetIntegerValueField(up, Quartz.kCGMouseEventClickState, count)
            try:
                self.safety.gate.post_guarded(
                    epoch, lambda ev=down: Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
                )
            except ActionRejected:
                return "Click interrupted by kill switch."
            time.sleep(0.025)
            # Always release the mouse button if down succeeded, even if interrupted mid-click.
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
            if count < clicks:
                time.sleep(0.04)

        if not self.safety.gate.is_current(epoch):
            return "Click interrupted by kill switch."
        self._emit_cue(x, y, f"{btn} click" if clicks == 1 else f"{clicks}x click", 0.7)
        return f"Clicked {btn} ({clicks}x) at ({x:.0f}, {y:.0f})."

    def click_element(self, element_id: int, button: str = "left", clicks: int = 1) -> str:
        """Click a numbered Set-of-Mark Accessibility element by its badge ID."""
        if self.observation_store is not None:
            el, _, err = self.observation_store.resolve_som(
                element_id, observation_id=self._current_observation_id()
            )
            if el is None:
                return err
        else:
            el = get_som_element(element_id)
            if el is None:
                ids = list_som_ids()
                return f"Element #{element_id} not found in latest screenshot (available IDs: {ids[:20]})."
        label = el.label or el.role
        res = self.click(el.cx, el.cy, button=button, clicks=clicks)
        return f"Element #{element_id} ({label}): {res}"

    def type_into_element(self, element_id: int, text: str, press_enter: bool = True) -> str:
        """Click a numbered Set-of-Mark field by ID to focus it, then type text and optionally submit."""
        if self.observation_store is not None:
            el, _, err = self.observation_store.resolve_som(
                element_id, observation_id=self._current_observation_id()
            )
            if el is None:
                return err
        else:
            el = get_som_element(element_id)
            if el is None:
                ids = list_som_ids()
                return f"Element #{element_id} not found in latest screenshot (available IDs: {ids[:20]})."
        click_res = self.click(el.cx, el.cy, button="left", clicks=1)
        if (
            self.safety.dry_run
            or not self.safety.gate.is_current(self._current_epoch())
            or click_res.startswith("Refused:")
        ):
            return f"Element #{element_id} ({el.label or el.role}): {click_res}"
        time.sleep(0.08)
        type_res = self.type_and_submit(text, press_enter=press_enter)
        return f"Element #{element_id} ({el.label or el.role}): {type_res}"

    def drag(self, x1: float, y1: float, x2: float, y2: float, steps: int = 12) -> str:
        epoch = self._current_epoch()
        px1, py1 = norm_to_logical(x1, y1)
        px2, py2 = norm_to_logical(x2, y2)
        ok, msg = self.safety.check_allowed(
            f"drag(({x1:.0f},{y1:.0f}) -> ({x2:.0f},{y2:.0f}))", epoch=epoch
        )
        if not ok:
            return msg

        refusal = self._check_pointer_guard(x1, y1)
        if refusal is not None:
            return refusal

        def _make_release(rx: float, ry: float) -> Callable[[], None]:
            def _rel() -> None:
                up_ev = Quartz.CGEventCreateMouseEvent(
                    None, Quartz.kCGEventLeftMouseUp, (rx, ry), Quartz.kCGMouseButtonLeft
                )
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, up_ev)

            return _rel

        down = Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventLeftMouseDown, (px1, py1), Quartz.kCGMouseButtonLeft
        )
        try:
            self.safety.gate.post_guarded(
                epoch,
                lambda: Quartz.CGEventPost(Quartz.kCGHIDEventTap, down),
                drag_state="down",
                release_fn=_make_release(px1, py1),
            )
        except ActionRejected:
            return "Drag interrupted by kill switch."

        try:
            time.sleep(0.03)
            steps = max(2, min(40, int(steps)))
            for i in range(1, steps + 1):
                t = i / float(steps)
                cx = px1 + (px2 - px1) * t
                cy = py1 + (py2 - py1) * t
                drag_ev = Quartz.CGEventCreateMouseEvent(
                    None, Quartz.kCGEventLeftMouseDragged, (cx, cy), Quartz.kCGMouseButtonLeft
                )
                try:
                    self.safety.gate.post_guarded(
                        epoch,
                        lambda ev=drag_ev: Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev),
                        drag_state="move",
                        release_fn=_make_release(cx, cy),
                    )
                except ActionRejected:
                    return "Drag interrupted by kill switch."
                time.sleep(0.015)

            up = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventLeftMouseUp, (px2, py2), Quartz.kCGMouseButtonLeft
            )
            try:
                self.safety.gate.post_guarded(
                    epoch,
                    lambda: Quartz.CGEventPost(Quartz.kCGHIDEventTap, up),
                    drag_state="up",
                )
            except ActionRejected:
                return "Drag interrupted by kill switch."
            return f"Dragged from ({x1:.0f}, {y1:.0f}) to ({x2:.0f}, {y2:.0f})."
        finally:
            self.safety.gate.release_drag(epoch=epoch)

    def scroll(self, dy: int, dx: int = 0, x: float | None = None, y: float | None = None) -> str:
        ok, msg = self.safety.check_allowed(f"scroll(dy={dy}, dx={dx}, x={x}, y={y})")
        if not ok:
            return msg

        if x is not None and y is not None:
            px, py = norm_to_logical(x, y)
            move = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventMouseMoved, (px, py), Quartz.kCGMouseButtonLeft
            )
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, move)
            time.sleep(0.02)

        ev = Quartz.CGEventCreateScrollWheelEvent(
            None, Quartz.kCGScrollEventUnitLine, 2, int(dy), int(dx)
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        return f"Scrolled dy={dy}, dx={dx}."

    def type_text(self, text: str) -> str:
        epoch = self._current_epoch()
        preview = text if len(text) <= 60 else text[:57] + "..."
        ok, msg = self.safety.check_allowed(f"type_text({preview!r})", epoch=epoch)
        if not ok:
            return msg

        refusal = self._check_keyboard_guard()
        if refusal is not None:
            return refusal

        for ch in text:
            if not self.safety.gate.is_current(epoch):
                return "Typing interrupted by kill switch."
            if ch == "\n":
                self._post_keycode(KEYCODES["return"], 0)
            elif ch == "\t":
                self._post_keycode(KEYCODES["tab"], 0)
            else:
                down = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
                up = Quartz.CGEventCreateKeyboardEvent(None, 0, False)
                Quartz.CGEventKeyboardSetUnicodeString(down, len(ch), ch)
                Quartz.CGEventKeyboardSetUnicodeString(up, len(ch), ch)
                try:
                    self.safety.gate.post_guarded(
                        epoch,
                        lambda d=down, u=up: (
                            Quartz.CGEventPost(Quartz.kCGHIDEventTap, d),
                            Quartz.CGEventPost(Quartz.kCGHIDEventTap, u),
                        ),
                    )
                except ActionRejected:
                    return "Typing interrupted by kill switch."
            time.sleep(0.003)
        return f"Typed {len(text)} characters."

    def _frontmost_window_title(self) -> str:
        script = (
            'tell application "System Events" to tell (first application process whose frontmost is true) '
            'to try\nreturn name of front window\non error\nreturn ""\nend try'
        )
        try:
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=2)
            return proc.stdout.strip() if proc.returncode == 0 else ""
        except Exception:
            return ""

    def type_and_submit(self, text: str, press_enter: bool = True) -> str:
        """Type text into the currently focused window/terminal and optionally press Return."""
        epoch = self._current_epoch()
        preview = text if len(text) <= 60 else text[:57] + "..."
        sensitive = press_enter and is_sensitive_shell_command(text)
        ok, msg = self.safety.check_allowed(
            f"type_and_submit({preview!r}, press_enter={press_enter})",
            sensitive=sensitive,
            epoch=epoch,
        )
        if not ok:
            return msg

        refusal = self._check_keyboard_guard()
        if refusal is not None:
            return refusal

        if not self.safety.full_access and "voice-control (background)" in self._frontmost_window_title().lower():
            return (
                "Refused: the currently focused window is the voice-control log window itself, "
                "not an interactive shell or target app. Use run_shell_command or run_in_terminal "
                "for shell commands, or click the target window first."
            )

        for ch in text:
            if not self.safety.gate.is_current(epoch):
                return "Typing interrupted by kill switch."
            if ch == "\n":
                self._post_keycode(KEYCODES["return"], 0)
            elif ch == "\t":
                self._post_keycode(KEYCODES["tab"], 0)
            else:
                down = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
                up = Quartz.CGEventCreateKeyboardEvent(None, 0, False)
                Quartz.CGEventKeyboardSetUnicodeString(down, len(ch), ch)
                Quartz.CGEventKeyboardSetUnicodeString(up, len(ch), ch)
                try:
                    self.safety.gate.post_guarded(
                        epoch,
                        lambda d=down, u=up: (
                            Quartz.CGEventPost(Quartz.kCGHIDEventTap, d),
                            Quartz.CGEventPost(Quartz.kCGHIDEventTap, u),
                        ),
                    )
                except ActionRejected:
                    return "Typing interrupted by kill switch."
            time.sleep(0.003)

        if press_enter and self.safety.gate.is_current(epoch):
            time.sleep(0.03)
            self._post_keycode(KEYCODES["return"], 0)
            return f"Typed {len(text)} characters and pressed Return."
        return f"Typed {len(text)} characters."

    def run_shell_command(self, command: str, cwd: str | None = None) -> str:
        """Run a zsh command directly and return concise stdout/stderr."""
        cmd = command.strip()
        if not cmd:
            return "Command cannot be empty."
        sensitive = is_sensitive_shell_command(cmd)
        ok, msg = self.safety.check_allowed(
            f"run_shell_command({cmd!r}, cwd={cwd!r})", sensitive=sensitive
        )
        if not ok:
            return msg

        try:
            proc = subprocess.run(
                ["zsh", "-lc", cmd],
                cwd=cwd or None,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            return f"Command timed out after 15s: {cmd}"

        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        combined = out if out else err
        if out and err:
            combined = f"{out}\n[stderr] {err}"
        if len(combined) > 2000:
            combined = combined[:1997] + "..."
        if not combined:
            combined = "(no output)"
        return f"Exit {proc.returncode}:\n{combined}"

    def run_in_terminal(self, command: str) -> str:
        """Run a command visibly in a real interactive macOS Terminal window."""
        cmd = command.strip()
        if not cmd:
            return "Command cannot be empty."
        sensitive = is_sensitive_shell_command(cmd)
        ok, msg = self.safety.check_allowed(f"run_in_terminal({cmd!r})", sensitive=sensitive)
        if not ok:
            return msg

        escaped = cmd.replace("\\", "\\\\").replace('"', '\\"')
        script = f'tell application "Terminal"\nactivate\ndo script "{escaped}"\nend tell'
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=5)
        if proc.returncode != 0:
            return f"Failed to run in Terminal: {proc.stderr.strip()}"
        return f"Executed in Terminal: {cmd}"

    def run_applescript(self, script: str, language: str = "AppleScript") -> str:
        """Execute an AppleScript or JXA snippet via osascript and return stdout/stderr."""
        epoch = self._current_epoch()
        src = script.strip()
        if not src:
            return "Script cannot be empty."
        lang = language.strip() or "AppleScript"
        preview = src if len(src) <= 80 else src[:77] + "..."
        ok, msg = self.safety.check_allowed(
            f"run_applescript({lang}: {preview!r})", epoch=epoch
        )
        if not ok:
            return msg

        cmd = ["osascript"]
        if lang.lower() in ("javascript", "jxa"):
            cmd.extend(["-l", "JavaScript"])
        cmd.extend(["-e", src])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            return "AppleScript timed out after 20s."
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode != 0:
            return f"Failed AppleScript (exit {proc.returncode}): {err or out}"
        return out if out else "AppleScript executed successfully."

    def manage_windows(self, action: str, app_name: str = "") -> str:
        """High-level macOS window manager: minimize_all, hide_others, show_desktop, minimize, maximize, tile_left, tile_right, center."""
        epoch = self._current_epoch()
        act = action.strip().lower().replace("-", "_").replace(" ", "_")
        target_app = app_name.strip()
        ok, msg = self.safety.check_allowed(
            f"manage_windows({act!r}, app_name={target_app!r})", epoch=epoch
        )
        if not ok:
            return msg

        esc_app = target_app.replace("\\", "\\\\").replace('"', '\\"')
        sw, sh = get_logical_screen_size()
        w_int, h_int = int(sw), int(sh)
        menu_h = 28

        if act in ("minimize_all", "show_desktop", "hide_all"):
            collapse_finder = (
                'try\n  tell application "Finder" to set collapsed of every window to true\nend try\n'
                if target_app.lower() != "finder"
                else ""
            )
            if target_app:
                script = (
                    'tell application "System Events"\n'
                    f'  set visible of every process whose background only is false and name is not "{esc_app}" to false\n'
                    "end tell\n"
                    + collapse_finder
                    + f'return "Hid all apps except {esc_app}."'
                )
            else:
                script = (
                    'tell application "System Events"\n'
                    "  set visible of every process whose background only is false to false\n"
                    "end tell\n"
                    + collapse_finder
                    + 'return "Minimized/hid all open windows."'
                )
        elif act == "hide_others":
            collapse_finder = (
                'try\n  tell application "Finder" to set collapsed of every window to true\nend try\n'
                if target_app.lower() != "finder"
                else ""
            )
            if target_app:
                script = (
                    f'tell application "{esc_app}" to activate\n'
                    'tell application "System Events"\n'
                    f'  set visible of every process whose background only is false and name is not "{esc_app}" to false\n'
                    "end tell\n"
                    + collapse_finder
                    + f'return "Hid all other apps except {esc_app}."'
                )
            else:
                script = (
                    'tell application "System Events"\n'
                    "  set frontName to name of first application process whose frontmost is true\n"
                    "  set visible of every process whose background only is false and name is not frontName to false\n"
                    '  if frontName is not "Finder" then\n'
                    '    try\n      tell application "Finder" to set collapsed of every window to true\n    end try\n'
                    "  end if\n"
                    '  return "Hid all apps except " & frontName & "."\n'
                    "end tell"
                )
        elif act == "minimize":
            if target_app:
                script = (
                    'tell application "System Events"\n'
                    f'  tell process "{esc_app}"\n'
                    "    if (count of windows) > 0 then set value of attribute \"AXMinimized\" of window 1 to true\n"
                    "  end tell\n"
                    "end tell\n"
                    f'return "Minimized {esc_app}."'
                )
            else:
                script = (
                    'tell application "System Events"\n'
                    "  tell (first application process whose frontmost is true)\n"
                    '    if (count of windows) > 0 then set value of attribute "AXMinimized" of window 1 to true\n'
                    "  end tell\n"
                    "end tell\n"
                    'return "Minimized front window."'
                )
        elif act in ("maximize", "tile_left", "tile_right", "center"):
            if act == "maximize":
                x, y, w, h = 0, menu_h, w_int, h_int - menu_h
            elif act == "tile_left":
                x, y, w, h = 0, menu_h, w_int // 2, h_int - menu_h
            elif act == "tile_right":
                x, y, w, h = w_int // 2, menu_h, w_int - (w_int // 2), h_int - menu_h
            else:
                cw, ch = int(w_int * 0.72), int((h_int - menu_h) * 0.80)
                x, y, w, h = (w_int - cw) // 2, menu_h + ((h_int - menu_h - ch) // 2), cw, ch

            proc_sel = (
                f'process "{esc_app}"'
                if target_app
                else "(first application process whose frontmost is true)"
            )
            script = (
                (f'tell application "{esc_app}" to activate\n' if target_app else "")
                + 'tell application "System Events"\n'
                + f"  tell {proc_sel}\n"
                + "    if (count of windows) > 0 then\n"
                + f"      set position of window 1 to {{{x}, {y}}}\n"
                + f"      set size of window 1 to {{{w}, {h}}}\n"
                + "    end if\n"
                + "  end tell\n"
                + "end tell\n"
                + f'return "Window {act} applied ({w}x{h} at {x},{y})."'
            )
        elif act == "close_window":
            proc_sel = (
                f'process "{esc_app}"'
                if target_app
                else "(first application process whose frontmost is true)"
            )
            script = (
                'tell application "System Events"\n'
                f"  tell {proc_sel}\n"
                '    keystroke "w" using command down\n'
                "  end tell\n"
                "end tell\n"
                'return "Closed front window."'
            )
        else:
            return (
                f"Unknown window action: {action!r}. Use minimize_all, hide_others, show_desktop, "
                "minimize, maximize, tile_left, tile_right, center, or close_window."
            )

        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=8)
        if proc.returncode != 0:
            return f"Failed to {act}: {proc.stderr.strip()}"
        base_msg = proc.stdout.strip() or f"Completed {act}."

        # Double-check real macOS window state after mutating windows
        time.sleep(0.2)
        remaining = self.list_windows()
        if act in ("minimize_all", "show_desktop", "hide_all") and not target_app:
            if remaining == "No visible windows found.":
                return "VERIFIED: All windows minimized/hidden (0 visible windows remaining)."
            return f"PARTIAL: {base_msg} Still visible on screen:\n{remaining}"
        return f"VERIFIED: {base_msg}\nVisible windows now:\n{remaining}"

    def mac_exec(
        self,
        command: str,
        *,
        mode: str = "shell",
        cwd: str | None = None,
        timeout: int = 30,
    ) -> str:
        """Unified full-Mac execution tool: shell (zsh), applescript, jxa, python, clipboard_read, clipboard_write."""
        epoch = self._current_epoch()
        m = (mode or "shell").strip().lower()
        t_sec = max(1, min(60, int(timeout)))

        if m == "clipboard_read":
            ok, msg = self.safety.check_allowed("mac_exec(clipboard_read)", epoch=epoch)
            if not ok:
                return msg
            proc = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=5)
            out = proc.stdout or ""
            return out[:3000] if out else "(clipboard is empty)"

        if m == "clipboard_write":
            ok, msg = self.safety.check_allowed("mac_exec(clipboard_write)", epoch=epoch)
            if not ok:
                return msg
            subprocess.run(["pbcopy"], input=command, text=True, capture_output=True, timeout=5)
            return f"Copied {len(command)} characters to clipboard."

        src = command.strip()
        if not src:
            return "Command cannot be empty."

        if m in ("applescript", "jxa"):
            return self.run_applescript(src, language="JavaScript" if m == "jxa" else "AppleScript")

        sensitive = is_sensitive_shell_command(src)
        preview = src if len(src) <= 80 else src[:77] + "..."
        ok, msg = self.safety.check_allowed(
            f"mac_exec(mode={m}, cmd={preview!r}, cwd={cwd!r})",
            sensitive=sensitive,
            epoch=epoch,
        )
        if not ok:
            return msg

        if m == "python":
            argv = ["python3", "-c", src]
        elif m == "shell":
            argv = ["zsh", "-lc", src]
        else:
            return f"Unknown mac_exec mode: {mode!r}. Use shell, applescript, jxa, python, clipboard_read, or clipboard_write."

        try:
            proc = subprocess.run(
                argv,
                cwd=cwd or None,
                capture_output=True,
                text=True,
                timeout=t_sec,
            )
        except subprocess.TimeoutExpired:
            return f"Command timed out after {t_sec}s."

        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        combined = out if out else err
        if out and err:
            combined = f"{out}\n[stderr] {err}"
        if len(combined) > 3000:
            combined = combined[:2997] + "..."
        if not combined:
            combined = "(no output)"
        return f"Exit {proc.returncode}:\n{combined}"

    def press_key(self, key: str, modifiers: list[str] | None = None) -> str:
        epoch = self._current_epoch()
        mods = modifiers or []
        key_l = key.strip().lower()
        if key_l not in KEYCODES:
            return f"Unknown key: {key!r}. Supported keys include a-z, 0-9, return, tab, space, escape, backspace, up/down/left/right, f1-f12."

        if is_hard_blocked_shortcut(key_l, mods):
            combo = "+".join([*mods, key_l]) if mods else key_l
            return f"Refused: shortcut {combo!r} is off limits (locks or logs out the session)."

        sensitive = is_sensitive_shortcut(key_l, mods)
        ok, msg = self.safety.check_allowed(
            f"press_key({key_l!r}, modifiers={mods})", sensitive=sensitive, epoch=epoch
        )
        if not ok:
            return msg

        refusal = self._check_keyboard_guard()
        if refusal is not None:
            return refusal

        flags = 0
        for m in mods:
            m_l = m.strip().lower()
            if m_l not in MODIFIER_FLAGS:
                return f"Unknown modifier: {m!r}. Use cmd, shift, alt/option, or ctrl."
            flags |= MODIFIER_FLAGS[m_l]

        try:
            self.safety.gate.post_guarded(
                epoch, lambda: self._post_keycode(KEYCODES[key_l], flags)
            )
        except ActionRejected:
            return "Key press interrupted by kill switch."
        combo = "+".join([*mods, key_l]) if mods else key_l
        return f"Pressed {combo}."

    def open_app(self, app_name: str) -> str:
        epoch = self._current_epoch()
        name = app_name.strip()
        if not name:
            return "App name cannot be empty."
        if is_blocked_app_name(name):
            return f"Refused: {name!r} is off limits for automated control."
        ok, msg = self.safety.check_allowed(f"open_app({name!r})", epoch=epoch)
        if not ok:
            return msg

        proc = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=5)
        if proc.returncode != 0:
            return f"Failed to open {name!r}: {proc.stderr.strip()}"
        escaped = name.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run(
            ["osascript", "-e", f'tell application "{escaped}" to activate'],
            capture_output=True,
            text=True,
            timeout=3,
        )
        # Double-check that the app actually has a visible window (not just a menu bar)
        time.sleep(0.25)
        wins = self.list_windows()
        name_low = name.lower()
        matching = [ln for ln in wins.splitlines() if name_low in ln.lower()]
        if not matching:
            if name_low == "terminal":
                reopen_script = 'tell application "Terminal"\nactivate\ndo script ""\nend tell'
            else:
                reopen_script = f'tell application "{escaped}"\nreopen\nactivate\nend tell'
            subprocess.run(
                ["osascript", "-e", reopen_script],
                capture_output=True,
                text=True,
                timeout=3,
            )
            time.sleep(0.25)
            wins = self.list_windows()
            matching = [ln for ln in wins.splitlines() if name_low in ln.lower()]

        _, active_app, _ = frontmost_app_info()
        if matching:
            return (
                f"VERIFIED: Opened {name!r} and brought it to the front "
                f"(active_app={active_app!r}, visible_windows={len(matching)}: {matching[0]})."
            )
        return (
            f"PARTIAL: Launched {name!r} (active_app={active_app!r}), "
            f"but no visible window for {name!r} detected yet. Visible windows:\n{wins}"
        )

    def open_url(self, url: str, app: str | None = None) -> str:
        u = url.strip()
        if not (u.startswith("https://") or u.startswith("http://")):
            return "Refused: open_url only allows http:// or https:// URLs."
        app_name = app.strip() if app else None
        if not app_name:
            active = self.get_active_app().removeprefix("Active app: ").strip()
            if active in BROWSERS:
                app_name = active
        desc = f"open_url({u!r}, app={app_name!r})" if app_name else f"open_url({u!r})"
        ok, msg = self.safety.check_allowed(desc)
        if not ok:
            return msg

        cmd = ["open", "-a", app_name, u] if app_name else ["open", u]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if proc.returncode != 0:
            return f"Failed to open URL: {proc.stderr.strip()}"
        if app_name:
            escaped = app_name.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(
                ["osascript", "-e", f'tell application "{escaped}" to activate'],
                capture_output=True,
                text=True,
                timeout=3,
            )
            return f"Opened {u} in {app_name} and brought it to the front."
        return f"Opened URL {u}."

    def get_active_app(self) -> str:
        script = (
            'tell application "System Events" to get name of first application process '
            'whose frontmost is true'
        )
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=3)
        if proc.returncode != 0:
            return f"Could not query active app: {proc.stderr.strip()}"
        return f"Active app: {proc.stdout.strip()}"

    def wait(self, seconds: float) -> str:
        dur = max(0.1, min(5.0, float(seconds)))
        if self.safety.dry_run:
            return f"[DRY RUN] Would wait {dur:.1f}s."
        end = time.monotonic() + dur
        while time.monotonic() < end:
            if self.safety.interrupted:
                return "Wait interrupted by kill switch."
            time.sleep(0.05)
        return f"Waited {dur:.1f}s."

    @staticmethod
    def _post_keycode(keycode: int, flags: int) -> None:
        down = Quartz.CGEventCreateKeyboardEvent(None, keycode, True)
        up = Quartz.CGEventCreateKeyboardEvent(None, keycode, False)
        if flags:
            Quartz.CGEventSetFlags(down, flags)
            Quartz.CGEventSetFlags(up, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        time.sleep(0.015)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
