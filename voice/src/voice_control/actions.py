"""Native macOS computer-use actions via Quartz CGEvent + safety guardrails."""

from __future__ import annotations

import subprocess
import threading
import time
from typing import Callable, Iterable

import Quartz

from .a11y import get_som_element, list_som_ids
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
    """Manages kill-switch state, dry-run mode, and sensitive action confirmations."""

    def __init__(self, *, dry_run: bool = False, confirm_sensitive: bool = True) -> None:
        self.dry_run = dry_run
        self.confirm_sensitive = confirm_sensitive
        self._interrupted = threading.Event()

    @property
    def interrupted(self) -> bool:
        return self._interrupted.is_set()

    def trigger_kill_switch(self) -> None:
        self._interrupted.set()

    def reset_kill_switch(self) -> None:
        self._interrupted.clear()

    def check_allowed(self, description: str, *, sensitive: bool = False) -> tuple[bool, str]:
        if self.interrupted:
            return False, "Action aborted: kill switch is active (start a new voice turn to resume)."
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
    ) -> None:
        self.safety = safety
        self._on_visual_cue = on_visual_cue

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
        if self.safety.interrupted:
            return False
        origin = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        started = time.monotonic()
        while True:
            if self.safety.interrupted:
                return False
            t = min(1.0, (time.monotonic() - started) / duration) if duration > 0 else 1.0
            eased = 1.0 - (1.0 - t) ** 3
            point = (origin.x + (px - origin.x) * eased, origin.y + (py - origin.y) * eased)
            event = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventMouseMoved, point, Quartz.kCGMouseButtonLeft
            )
            if self.safety.interrupted:
                return False
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
            if t >= 1.0:
                return not self.safety.interrupted
            time.sleep(min(1.0 / 120.0, max(0.0, duration - (time.monotonic() - started))))

    def move_mouse(self, x: float, y: float) -> str:
        px, py = norm_to_logical(x, y)
        ok, msg = self.safety.check_allowed(f"move_mouse({x:.0f}, {y:.0f}) -> ({px:.0f}, {py:.0f})")
        if not ok:
            return msg
        if not self._glide_mouse(px, py):
            return "Move interrupted by kill switch."
        self._emit_cue(x, y, "", 0.8)
        return f"Moved cursor to ({x:.0f}, {y:.0f})."

    def click(self, x: float, y: float, button: str = "left", clicks: int = 1) -> str:
        btn = button.strip().lower()
        clicks = max(1, min(3, int(clicks)))
        px, py = norm_to_logical(x, y)
        ok, msg = self.safety.check_allowed(
            f"click({btn}, clicks={clicks}, x={x:.0f}, y={y:.0f}) -> ({px:.0f}, {py:.0f})"
        )
        if not ok:
            return msg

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
            if self.safety.interrupted:
                return "Click interrupted by kill switch."
            down = Quartz.CGEventCreateMouseEvent(None, down_t, (px, py), cg_btn)
            up = Quartz.CGEventCreateMouseEvent(None, up_t, (px, py), cg_btn)
            Quartz.CGEventSetIntegerValueField(down, Quartz.kCGMouseEventClickState, count)
            Quartz.CGEventSetIntegerValueField(up, Quartz.kCGMouseEventClickState, count)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
            time.sleep(0.025)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
            if count < clicks:
                time.sleep(0.04)

        if self.safety.interrupted:
            return "Click interrupted by kill switch."
        self._emit_cue(x, y, f"{btn} click" if clicks == 1 else f"{clicks}x click", 0.7)
        return f"Clicked {btn} ({clicks}x) at ({x:.0f}, {y:.0f})."

    def click_element(self, element_id: int, button: str = "left", clicks: int = 1) -> str:
        """Click a numbered Set-of-Mark Accessibility element by its badge ID."""
        el = get_som_element(element_id)
        if el is None:
            ids = list_som_ids()
            return f"Element #{element_id} not found in latest screenshot (available IDs: {ids[:20]})."
        label = el.label or el.role
        res = self.click(el.cx, el.cy, button=button, clicks=clicks)
        return f"Element #{element_id} ({label}): {res}"

    def type_into_element(self, element_id: int, text: str, press_enter: bool = True) -> str:
        """Click a numbered Set-of-Mark field by ID to focus it, then type text and optionally submit."""
        el = get_som_element(element_id)
        if el is None:
            ids = list_som_ids()
            return f"Element #{element_id} not found in latest screenshot (available IDs: {ids[:20]})."
        click_res = self.click(el.cx, el.cy, button="left", clicks=1)
        if self.safety.dry_run or self.safety.interrupted:
            return f"Element #{element_id} ({el.label or el.role}): {click_res}"
        time.sleep(0.08)
        type_res = self.type_and_submit(text, press_enter=press_enter)
        return f"Element #{element_id} ({el.label or el.role}): {type_res}"

    def drag(self, x1: float, y1: float, x2: float, y2: float, steps: int = 12) -> str:
        px1, py1 = norm_to_logical(x1, y1)
        px2, py2 = norm_to_logical(x2, y2)
        ok, msg = self.safety.check_allowed(
            f"drag(({x1:.0f},{y1:.0f}) -> ({x2:.0f},{y2:.0f}))"
        )
        if not ok:
            return msg

        down = Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventLeftMouseDown, (px1, py1), Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        time.sleep(0.03)

        steps = max(2, min(40, int(steps)))
        for i in range(1, steps + 1):
            if self.safety.interrupted:
                up = Quartz.CGEventCreateMouseEvent(
                    None, Quartz.kCGEventLeftMouseUp, (px1, py1), Quartz.kCGMouseButtonLeft
                )
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
                return "Drag interrupted by kill switch."
            t = i / float(steps)
            cx = px1 + (px2 - px1) * t
            cy = py1 + (py2 - py1) * t
            drag_ev = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventLeftMouseDragged, (cx, cy), Quartz.kCGMouseButtonLeft
            )
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, drag_ev)
            time.sleep(0.015)

        up = Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventLeftMouseUp, (px2, py2), Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
        return f"Dragged from ({x1:.0f}, {y1:.0f}) to ({x2:.0f}, {y2:.0f})."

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
        preview = text if len(text) <= 60 else text[:57] + "..."
        ok, msg = self.safety.check_allowed(f"type_text({preview!r})")
        if not ok:
            return msg

        for ch in text:
            if self.safety.interrupted:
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
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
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
        preview = text if len(text) <= 60 else text[:57] + "..."
        sensitive = press_enter and is_sensitive_shell_command(text)
        ok, msg = self.safety.check_allowed(
            f"type_and_submit({preview!r}, press_enter={press_enter})",
            sensitive=sensitive,
        )
        if not ok:
            return msg

        if "voice-control" in self._frontmost_window_title().lower():
            return (
                "Refused: the currently focused window is the voice-control log window itself, "
                "not an interactive shell or target app. Use run_shell_command or run_in_terminal "
                "for shell commands, or click the target window first."
            )

        for ch in text:
            if self.safety.interrupted:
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
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
            time.sleep(0.003)

        if press_enter and not self.safety.interrupted:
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

    def press_key(self, key: str, modifiers: list[str] | None = None) -> str:
        mods = modifiers or []
        key_l = key.strip().lower()
        if key_l not in KEYCODES:
            return f"Unknown key: {key!r}. Supported keys include a-z, 0-9, return, tab, space, escape, backspace, up/down/left/right, f1-f12."

        sensitive = is_sensitive_shortcut(key_l, mods)
        ok, msg = self.safety.check_allowed(
            f"press_key({key_l!r}, modifiers={mods})", sensitive=sensitive
        )
        if not ok:
            return msg

        flags = 0
        for m in mods:
            m_l = m.strip().lower()
            if m_l not in MODIFIER_FLAGS:
                return f"Unknown modifier: {m!r}. Use cmd, shift, alt/option, or ctrl."
            flags |= MODIFIER_FLAGS[m_l]

        self._post_keycode(KEYCODES[key_l], flags)
        combo = "+".join([*mods, key_l]) if mods else key_l
        return f"Pressed {combo}."

    def open_app(self, app_name: str) -> str:
        name = app_name.strip()
        if not name:
            return "App name cannot be empty."
        ok, msg = self.safety.check_allowed(f"open_app({name!r})")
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
        return f"Opened application {name!r} and brought it to the front."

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
