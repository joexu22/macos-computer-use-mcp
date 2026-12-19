"""Native macOS click-through floating HUD & screen highlight overlay (PyObjC AppKit).

Inspired by OpenAI Skydive and Clicky:
- Non-activating, click-through transparent overlay across all Spaces
- Excluded from screencapture (NSWindowSharingNone) so Gemini sees a clean screen
- Top-center status pill + animated target rings & callout labels
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import queue
import signal
import threading
import time
from typing import Callable


@dataclass
class VisualCue:
    x_norm: float
    y_norm: float
    label: str
    created_at: float
    duration: float


class OverlayController:
    """Thread-safe controller for updating the HUD status and on-screen cues."""

    def __init__(self) -> None:
        self._events: queue.Queue[tuple] = queue.Queue()
        self._stop_requested = threading.Event()
        self._on_toggle_persistent: Callable[[], None] | None = None
        self._on_kill_switch: Callable[[], None] | None = None
        self._on_quit: Callable[[], None] | None = None

    def register_actions(
        self,
        *,
        on_toggle_persistent: Callable[[], None] | None = None,
        on_kill_switch: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        """Bind live agent callbacks to the macOS menu bar status item."""
        self._on_toggle_persistent = on_toggle_persistent
        self._on_kill_switch = on_kill_switch
        self._on_quit = on_quit

    def set_status(self, state: str, detail: str = "") -> None:
        self._events.put(("status", state, detail))

    def show_cue(self, x_norm: float, y_norm: float, label: str = "", duration: float = 1.5) -> None:
        self._events.put(("cue", float(x_norm), float(y_norm), str(label), float(duration)))

    def show_result(self, text: str, outcome: str = "success") -> None:
        """Keep the latest result visible independently of transient speaking/idle status."""
        clean = " ".join(str(text).split())
        self._events.put(("result", clean[:55] + "..." if len(clean) > 58 else clean, outcome))

    def stop(self) -> None:
        self._stop_requested.set()
        self._events.put(("stop",))


class NullOverlay(OverlayController):
    """No-op overlay for headless / --no-overlay / test runs."""

    def set_status(self, state: str, detail: str = "") -> None:
        pass

    def show_cue(self, x_norm: float, y_norm: float, label: str = "", duration: float = 1.5) -> None:
        pass

    def show_result(self, text: str, outcome: str = "success") -> None:
        pass

    def stop(self) -> None:
        self._stop_requested.set()


STATE_STYLES: dict[str, tuple[tuple[float, float, float], str]] = {
    "idle": ((0.55, 0.62, 0.72), "Hold ⌃⌥⌘  ·  ⌃⌥⌘ Space = persistent  ·  ⌃⌥⌘ Q = quit"),
    "hands_free_idle": ((0.22, 0.78, 0.62), "Persistent ON  ·  ⌃⌥⌘ Space = toggle  ·  ⌃⌥⌘ Q = quit"),
    "listening": ((0.18, 0.85, 0.48), "Listening..."),
    "acting": ((0.20, 0.78, 0.98), "Acting"),
    "speaking": ((0.46, 0.56, 1.00), "Speaking..."),
    "stopped": ((0.96, 0.30, 0.34), "Stopped (Esc×2)  ·  Hold ⌃⌥⌘  ·  ⌃⌥⌘ Q = quit"),
    "reconnecting": ((0.98, 0.72, 0.22), "Reconnecting..."),
}


def run_with_overlay(worker_fn: Callable[[OverlayController], None]) -> None:
    """Run AppKit overlay on the main thread while executing worker_fn in a background thread."""
    import AppKit
    import Foundation
    import objc

    controller = OverlayController()
    worker_exc: list[BaseException] = []

    def _worker_wrapper() -> None:
        try:
            worker_fn(controller)
        except BaseException as exc:
            worker_exc.append(exc)
        finally:
            controller.stop()

    class SkydiveOverlayView(AppKit.NSView):
        def initWithFrame_(self, frame):
            self = objc.super(SkydiveOverlayView, self).initWithFrame_(frame)
            if self is None:
                return None
            self._state = "idle"
            self._detail = ""
            self._cues: list[VisualCue] = []
            self._result = ""
            self._result_outcome = "success"
            self._result_at = 0.0
            self._dirty = True
            return self

        def isOpaque(self):
            return False

        def applyEvents_(self, ctrl):
            now = time.monotonic()
            changed = False

            while True:
                try:
                    ev = ctrl._events.get_nowait()
                except queue.Empty:
                    break
                kind = ev[0]
                if kind == "status":
                    _, st, det = ev
                    if st != self._state or det != self._detail:
                        self._state = st
                        self._detail = det
                        changed = True
                    if st in ("stopped", "listening"):
                        self._result = ""
                        self._cues.clear()
                        changed = True
                elif kind == "result":
                    _, self._result, self._result_outcome = ev
                    self._result_at = now
                    changed = True
                elif kind == "cue":
                    _, x, y, label, dur = ev
                    self._cues.append(VisualCue(x, y, label, now, max(0.3, dur)))
                    changed = True
                elif kind == "stop":
                    AppKit.NSApp.stop_(None)
                    wake_ev = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                        AppKit.NSEventTypeApplicationDefined,
                        Foundation.NSMakePoint(0, 0),
                        0,
                        0.0,
                        0,
                        None,
                        0,
                        0,
                        0,
                    )
                    AppKit.NSApp.postEvent_atStart_(wake_ev, True)
                    return

            # Expire finished cues
            before = len(self._cues)
            self._cues = [c for c in self._cues if (now - c.created_at) < c.duration]
            if len(self._cues) != before:
                changed = True
            if self._result and now - self._result_at >= 2.4:
                self._result = ""
                changed = True

            # Animate continuously while listening, speaking, acting, or showing cues
            animating = bool(self._cues) or bool(self._result) or self._state in ("listening", "speaking", "acting", "reconnecting")
            if changed or animating or self._dirty:
                self._dirty = False
                self.setNeedsDisplay_(True)

        def drawRect_(self, rect):
            AppKit.NSColor.clearColor().set()
            AppKit.NSRectFill(rect)

            bounds = self.bounds()
            sw = float(bounds.size.width)
            sh = float(bounds.size.height)
            now = time.monotonic()

            self._draw_hud_pill(sw, sh, now)
            for cue in self._cues:
                self._draw_cue(cue, sw, sh, now)

        def _draw_hud_pill(self, sw: float, sh: float, now: float) -> None:
            rgb, base_text = STATE_STYLES.get(self._state, STATE_STYLES["idle"])
            text = f"{base_text}  ·  {self._detail}" if self._detail else base_text
            if len(text) > 58:
                text = text[:55] + "..."

            font = AppKit.NSFont.systemFontOfSize_weight_(13.0, AppKit.NSFontWeightMedium)
            attrs = {
                AppKit.NSFontAttributeName: font,
                AppKit.NSForegroundColorAttributeName: AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.96, 0.98),
            }
            ns_text = Foundation.NSAttributedString.alloc().initWithString_attributes_(text, attrs)
            text_size = ns_text.size()

            result_text = None
            result_width = 0.0
            if self._result:
                result_rgb, prefix = {
                    "success": ((0.35, 0.95, 0.70), "✓"),
                    "failed": ((1.0, 0.57, 0.48), "!"),
                    "preview": ((0.75, 0.79, 0.88), "Preview"),
                }.get(self._result_outcome, ((0.75, 0.79, 0.88), "·"))
                age = now - self._result_at
                fade = min(1.0, max(0.0, (2.4 - age) / 0.25))
                result_text = Foundation.NSAttributedString.alloc().initWithString_attributes_(
                    f"{prefix}  {self._result}", {
                        AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(12.0, AppKit.NSFontWeightMedium),
                        AppKit.NSForegroundColorAttributeName: AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                            *result_rgb, fade
                        ),
                    }
                )
                result_width = result_text.size().width

            pad_x = 16.0
            dot_space = 18.0
            pill_w = max(text_size.width + dot_space, result_width) + pad_x * 2
            pill_h = 56.0 if result_text is not None else 32.0
            pill_x = (sw - pill_w) / 2.0
            pill_y = sh - pill_h - 36.0  # Just below macOS menu bar

            pill_rect = Foundation.NSMakeRect(pill_x, pill_y, pill_w, pill_h)
            path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                pill_rect, 16.0, 16.0
            )
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.07, 0.08, 0.11, 0.86).setFill()
            path.fill()

            pulse = 0.65 + 0.35 * math.sin(now * 6.0) if self._state in ("listening", "speaking", "acting") else 0.7
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(rgb[0], rgb[1], rgb[2], 0.55 * pulse).setStroke()
            path.setLineWidth_(1.25)
            path.stroke()

            # Glowing status dot
            dot_r = 4.5
            dot_cx = pill_x + pad_x + dot_r
            dot_cy = pill_y + pill_h - 16.0
            dot_rect = Foundation.NSMakeRect(dot_cx - dot_r, dot_cy - dot_r, dot_r * 2, dot_r * 2)
            dot_path = AppKit.NSBezierPath.bezierPathWithOvalInRect_(dot_rect)
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(rgb[0], rgb[1], rgb[2], pulse).setFill()
            dot_path.fill()

            text_x = dot_cx + dot_r + 9.0
            text_y = dot_cy - text_size.height / 2.0
            ns_text.drawAtPoint_(Foundation.NSMakePoint(text_x, text_y))
            if result_text is not None:
                rise = 4.0 * (1.0 - min(1.0, age / 0.16)) ** 3
                result_text.drawAtPoint_(Foundation.NSMakePoint(pill_x + pad_x, pill_y + 8.0 - rise))

        def _draw_cue(self, cue: VisualCue, sw: float, sh: float, now: float) -> None:
            t = max(0.0, min(1.0, (now - cue.created_at) / cue.duration))
            alpha = 1.0 - (t ** 2)

            cx = (max(0.0, min(1000.0, cue.x_norm)) / 1000.0) * sw
            # Flip Y from Quartz top-left origin to AppKit bottom-left origin
            cy = sh - (max(0.0, min(1000.0, cue.y_norm)) / 1000.0) * sh

            # Fast ease-out shockwave, fading independently from the held reticle.
            burst = min(1.0, (now - cue.created_at) / 0.42)
            r_outer = 12.0 + 34.0 * (1.0 - (1.0 - burst) ** 3)
            outer_rect = Foundation.NSMakeRect(cx - r_outer, cy - r_outer, r_outer * 2, r_outer * 2)
            outer_path = AppKit.NSBezierPath.bezierPathWithOvalInRect_(outer_rect)
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.18, 0.84, 1.0, 0.8 * (1.0 - burst)).setStroke()
            outer_path.setLineWidth_(1.5)
            outer_path.stroke()

            # Four separated crosshair arms settle inward; diagonal hitmarker on clicks.
            snap = 4.0 * (1.0 - min(1.0, (now - cue.created_at) / 0.12)) ** 3
            reticle = AppKit.NSBezierPath.bezierPath()
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                reticle.moveToPoint_(Foundation.NSMakePoint(cx + dx * (7 + snap), cy + dy * (7 + snap)))
                reticle.lineToPoint_(Foundation.NSMakePoint(cx + dx * (15 + snap), cy + dy * (15 + snap)))
            if cue.label.endswith("click"):
                for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                    reticle.moveToPoint_(Foundation.NSMakePoint(cx + dx * 4, cy + dy * 4))
                    reticle.lineToPoint_(Foundation.NSMakePoint(cx + dx * 8, cy + dy * 8))
            AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.04, 0.85 * alpha).setStroke()
            reticle.setLineWidth_(4.0)
            reticle.stroke()
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.60, 0.95, 1.0, alpha).setStroke()
            reticle.setLineWidth_(1.5)
            reticle.stroke()

            r_inner = 1.5
            inner_rect = Foundation.NSMakeRect(cx - r_inner, cy - r_inner, r_inner * 2, r_inner * 2)
            inner_path = AppKit.NSBezierPath.bezierPathWithOvalInRect_(inner_rect)
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.18, 0.84, 1.0, 0.95 * alpha).setFill()
            inner_path.fill()

            if cue.label:
                font = AppKit.NSFont.systemFontOfSize_weight_(12.0, AppKit.NSFontWeightSemibold)
                attrs = {
                    AppKit.NSFontAttributeName: font,
                    AppKit.NSForegroundColorAttributeName: AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.98, alpha),
                }
                ns_lbl = Foundation.NSAttributedString.alloc().initWithString_attributes_(cue.label[:58], attrs)
                sz = ns_lbl.size()
                bx = max(12.0, min(sw - sz.width - 24.0, cx + 22.0))
                by = max(12.0, min(sh - sz.height - 16.0, cy - sz.height / 2.0 + 8.0 * t))
                box = Foundation.NSMakeRect(bx - 8.0, by - 4.0, sz.width + 16.0, sz.height + 8.0)
                bp = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(box, 8.0, 8.0)
                AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.07, 0.08, 0.11, 0.88 * alpha).setFill()
                bp.fill()
                AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.18, 0.84, 1.0, 0.7 * alpha).setStroke()
                bp.setLineWidth_(1.0)
                bp.stroke()
                ns_lbl.drawAtPoint_(Foundation.NSMakePoint(bx, by))

    class OverlayTimerTarget(Foundation.NSObject):
        def initWithView_controller_statusMenuItem_(self, view, ctrl, status_item):
            self = objc.super(OverlayTimerTarget, self).init()
            if self is None:
                return None
            self._view = view
            self._ctrl = ctrl
            self._status_item = status_item
            self._last_state = ""
            return self

        def tick_(self, timer):
            self._view.applyEvents_(self._ctrl)
            if self._status_item is not None and self._view._state != self._last_state:
                self._last_state = self._view._state
                state_name = self._last_state.replace("_", " ").title()
                self._status_item.setTitle_(f"Voice Control · {state_name}")

        def togglePersistent_(self, sender):
            cb = self._ctrl._on_toggle_persistent
            if cb is not None:
                cb()

        def stopAction_(self, sender):
            cb = self._ctrl._on_kill_switch
            if cb is not None:
                cb()

        def quitApp_(self, sender):
            cb = self._ctrl._on_quit
            if cb is not None:
                cb()
            self._ctrl.stop()

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)

    screen = AppKit.NSScreen.mainScreen()
    frame = screen.frame() if screen is not None else Foundation.NSMakeRect(0, 0, 1440, 900)

    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        frame,
        AppKit.NSWindowStyleMaskBorderless,
        AppKit.NSBackingStoreBuffered,
        False,
    )
    window.setBackgroundColor_(AppKit.NSColor.clearColor())
    window.setOpaque_(False)
    window.setHasShadow_(False)
    window.setIgnoresMouseEvents_(True)
    window.setLevel_(AppKit.NSScreenSaverWindowLevel)
    window.setCollectionBehavior_(
        AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
        | AppKit.NSWindowCollectionBehaviorStationary
        | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
    )
    # Exclude HUD from screencapture so Gemini sees an unobstructed screen
    window.setSharingType_(AppKit.NSWindowSharingNone)

    view = SkydiveOverlayView.alloc().initWithFrame_(frame)
    window.setContentView_(view)
    window.orderFrontRegardless()

    # Native macOS menu bar icon for clear, one-click control & exit
    status_bar = AppKit.NSStatusBar.systemStatusBar()
    menubar_item = status_bar.statusItemWithLength_(AppKit.NSVariableStatusItemLength)
    btn = menubar_item.button()
    if btn is not None:
        btn.setTitle_("🎙️")
        btn.setToolTip_("Voice Control — Click to stop or quit (⌃⌥⌘ Q)")

    menu = AppKit.NSMenu.alloc().init()
    status_menu_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        "Voice Control · Idle", None, ""
    )
    status_menu_item.setEnabled_(False)
    menu.addItem_(status_menu_item)
    menu.addItem_(AppKit.NSMenuItem.separatorItem())

    target = OverlayTimerTarget.alloc().initWithView_controller_statusMenuItem_(
        view, controller, status_menu_item
    )

    toggle_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        "Toggle Persistent Listening (⌃⌥⌘ Space)", "togglePersistent:", ""
    )
    toggle_item.setTarget_(target)
    menu.addItem_(toggle_item)

    kill_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        "Stop Current Action (Esc×2)", "stopAction:", ""
    )
    kill_item.setTarget_(target)
    menu.addItem_(kill_item)

    menu.addItem_(AppKit.NSMenuItem.separatorItem())

    quit_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        "Quit Voice Control (⌃⌥⌘ Q)", "quitApp:", "q"
    )
    quit_item.setTarget_(target)
    menu.addItem_(quit_item)

    menubar_item.setMenu_(menu)

    timer = Foundation.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
        1.0 / 60.0, target, "tick:", None, True
    )

    def _sig_handler(signum, frame_obj) -> None:
        cb = controller._on_quit
        if cb is not None:
            try:
                cb()
            except Exception:
                pass
        controller.stop()

    prev_sigint = signal.signal(signal.SIGINT, _sig_handler)
    prev_sigterm = signal.signal(signal.SIGTERM, _sig_handler)

    worker = threading.Thread(target=_worker_wrapper, daemon=True, name="voice-agent")
    worker.start()

    try:
        app.run()
    finally:
        timer.invalidate()
        try:
            status_bar.removeStatusItem_(menubar_item)
        except Exception:
            pass
        window.orderOut_(None)
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)
        controller.stop()
        worker.join(timeout=1.5)

    if worker_exc and not isinstance(worker_exc[0], KeyboardInterrupt):
        raise worker_exc[0]
