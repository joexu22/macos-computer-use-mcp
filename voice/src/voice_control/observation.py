"""Frame-bound observations, window snapshots, and pre-action QuickGuard (adapted from Open Voice Cursor)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import os
import threading
import time
from typing import Any

import numpy as np

from .a11y import UIElementInfo
from .safety_gate import is_blocked_bundle_id


@dataclass(frozen=True)
class WindowStamp:
    """Lightweight immutable snapshot of one on-screen macOS window."""

    window_id: int
    pid: int
    x: float
    y: float
    w: float
    h: float
    layer: int = 0
    owner: str = ""
    is_own: bool = False

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px <= (self.x + self.w) and self.y <= py <= (self.y + self.h)


def hit_at(px: float, py: float, windows: tuple[WindowStamp, ...] | list[WindowStamp]) -> tuple[WindowStamp | None, WindowStamp | None]:
    """Return (frontmost_any_layer, topmost_normal_or_own) window under logical point (px, py)."""
    front: WindowStamp | None = None
    top: WindowStamp | None = None
    for win in windows:
        if win.contains(px, py):
            if front is None:
                front = win
            if top is None and (win.layer == 0 or win.is_own):
                top = win
            if front is not None and top is not None:
                break
    return front, top


def snapshot_windows(*, own_pid: int | None = None) -> tuple[WindowStamp, ...]:
    """Capture front-to-back on-screen macOS windows below the cursor window layer."""
    try:
        import Quartz
    except Exception:
        return ()

    pid_self = os.getpid() if own_pid is None else own_pid
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    raw_list = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
    try:
        cursor_layer = int(Quartz.CGWindowLevelForKey(Quartz.kCGCursorWindowLevelKey))
    except Exception:
        cursor_layer = 2147483630

    stamps: list[WindowStamp] = []
    for info in raw_list:
        alpha = float(info.get("kCGWindowAlpha", 1.0) or 0.0)
        if alpha <= 0.0:
            continue
        layer = int(info.get("kCGWindowLayer", 0) or 0)
        if layer >= cursor_layer:
            continue
        bounds = info.get("kCGWindowBounds") or {}
        bw = float(bounds.get("Width", 0.0) or 0.0)
        bh = float(bounds.get("Height", 0.0) or 0.0)
        if bw <= 0.0 or bh <= 0.0:
            continue
        win_id = int(info.get("kCGWindowNumber", 0) or 0)
        pid = int(info.get("kCGWindowOwnerPID", 0) or 0)
        owner = str(info.get("kCGWindowOwnerName", "") or "")
        is_own = pid == pid_self
        # Exclude our own transparent click-through HUD overlay (layer > 0) so it never blocks clicks.
        if is_own and layer > 0:
            continue
        stamps.append(
            WindowStamp(
                window_id=win_id,
                pid=pid,
                x=float(bounds.get("X", 0.0) or 0.0),
                y=float(bounds.get("Y", 0.0) or 0.0),
                w=bw,
                h=bh,
                layer=layer,
                owner=owner,
                is_own=is_own,
            )
        )
    return tuple(stamps)


def frontmost_app_info() -> tuple[int | None, str, str]:
    """Return (pid, localized_name, bundle_id) for the frontmost macOS application."""
    try:
        import AppKit

        front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is None:
            return None, "", ""
        pid = int(front.processIdentifier())
        name = str(front.localizedName() or "")
        bundle_id = str(front.bundleIdentifier() or "")
        return pid, name, bundle_id
    except Exception:
        return None, "", ""


def bundle_id_for_pid(pid: int | None) -> str:
    """Resolve macOS bundle identifier for a given PID (empty string if unavailable)."""
    if not pid or pid <= 0:
        return ""
    try:
        import AppKit

        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        if app is None:
            return ""
        return str(app.bundleIdentifier() or "")
    except Exception:
        return ""


@dataclass(frozen=True)
class Observation:
    """Immutable screen + window + Accessibility snapshot bound to a single `frame_id`."""

    frame_id: int
    captured_at: float
    logical_width: float
    logical_height: float
    encoded_width: int
    encoded_height: int
    raw_rgb: np.ndarray | None = None
    frontmost_pid: int | None = None
    frontmost_app: str = ""
    frontmost_bundle_id: str = ""
    windows: tuple[WindowStamp, ...] = ()
    som_elements: dict[int, UIElementInfo] = field(default_factory=dict)


class ObservationStore:
    """Thread-safe bounded store of frame-bound observations (replaces global mutable SoM map)."""

    def __init__(self, max_history: int = 8) -> None:
        self._lock = threading.Lock()
        self._next_id = 0
        self._history: deque[Observation] = deque(maxlen=max(1, max_history))
        self._by_id: dict[int, Observation] = {}

    def record(
        self,
        *,
        logical_width: float,
        logical_height: float,
        encoded_width: int,
        encoded_height: int,
        raw_rgb: np.ndarray | None = None,
        frontmost_pid: int | None = None,
        frontmost_app: str = "",
        frontmost_bundle_id: str = "",
        windows: tuple[WindowStamp, ...] = (),
        som_elements: dict[int, UIElementInfo] | None = None,
        captured_at: float | None = None,
    ) -> Observation:
        with self._lock:
            self._next_id += 1
            obs = Observation(
                frame_id=self._next_id,
                captured_at=time.monotonic() if captured_at is None else captured_at,
                logical_width=logical_width,
                logical_height=logical_height,
                encoded_width=encoded_width,
                encoded_height=encoded_height,
                raw_rgb=raw_rgb,
                frontmost_pid=frontmost_pid,
                frontmost_app=frontmost_app,
                frontmost_bundle_id=frontmost_bundle_id,
                windows=windows,
                som_elements=dict(som_elements or {}),
            )
            if len(self._history) == self._history.maxlen:
                evicted = self._history.popleft()
                self._by_id.pop(evicted.frame_id, None)
            self._history.append(obs)
            self._by_id[obs.frame_id] = obs
            return obs

    def latest(self) -> Observation | None:
        with self._lock:
            return self._history[-1] if self._history else None

    def get(self, frame_id: int | None) -> Observation | None:
        if frame_id is None:
            return self.latest()
        with self._lock:
            return self._by_id.get(frame_id)

    def resolve_som(
        self, element_id: int, *, observation_id: int | None = None
    ) -> tuple[UIElementInfo | None, Observation | None, str]:
        """Resolve a numbered SoM badge against a specific observation (or latest if None).

        Returns (element, observation, error_message).
        """
        obs = self.get(observation_id)
        if obs is None:
            if observation_id is not None:
                return None, None, f"Observation #{observation_id} expired; look at the latest screenshot."
            return None, None, "No observation captured yet."
        el = obs.som_elements.get(int(element_id))
        if el is None:
            ids = sorted(obs.som_elements.keys())
            return (
                None,
                obs,
                f"Element #{element_id} not found in screenshot #{obs.frame_id} (available IDs: {ids[:20]}).",
            )
        return el, obs, ""


@dataclass(frozen=True)
class GuardVerdict:
    ok: bool
    code: str = "clear"
    message: str = "ok"
    changed_fraction: float = 0.0


class QuickGuard:
    """Cheap pre-action target staleness & safety checks (adapted from Open Voice Cursor's QuickGuard)."""

    PATCH_W: int = 72
    PATCH_H: int = 32
    CHANNEL_THRESHOLD: int = 22
    MAX_CHANGED_FRACTION: float = 0.08

    @classmethod
    def changed_fraction(
        cls,
        old_rgb: np.ndarray | None,
        new_rgb: np.ndarray | None,
        norm_x: float,
        norm_y: float,
    ) -> float | None:
        """Fraction of pixels in a 72x32 patch around (norm_x, norm_y) where any RGB channel moved > 22."""
        if old_rgb is None or new_rgb is None:
            return None
        if old_rgb.shape != new_rgb.shape or old_rgb.ndim != 3 or old_rgb.shape[2] < 3:
            return None
        h, w = old_rgb.shape[:2]
        if w <= 0 or h <= 0:
            return None
        cx = (max(0.0, min(1000.0, float(norm_x))) / 1000.0) * w
        cy = (max(0.0, min(1000.0, float(norm_y))) / 1000.0) * h
        x0 = max(0, int(np.floor(cx - cls.PATCH_W / 2.0)))
        y0 = max(0, int(np.floor(cy - cls.PATCH_H / 2.0)))
        x1 = min(w, int(np.ceil(cx + cls.PATCH_W / 2.0)))
        y1 = min(h, int(np.ceil(cy + cls.PATCH_H / 2.0)))
        if x1 <= x0 or y1 <= y0:
            return None
        patch_a = old_rgb[y0:y1, x0:x1, :3].astype(np.int16)
        patch_b = new_rgb[y0:y1, x0:x1, :3].astype(np.int16)
        moved = np.any(np.abs(patch_a - patch_b) > cls.CHANNEL_THRESHOLD, axis=2)
        return float(np.mean(moved))

    def check_pointer(
        self,
        *,
        seen: Observation | None,
        latest: Observation | None,
        norm_x: float,
        norm_y: float,
        windows_now: tuple[WindowStamp, ...] | list[WindowStamp] | None = None,
        bundle_resolver: Any = bundle_id_for_pid,
    ) -> GuardVerdict:
        """Validate a pointer target before posting a click/drag."""
        if seen is None:
            return GuardVerdict(ok=True)

        px = (max(0.0, min(1000.0, float(norm_x))) / 1000.0) * seen.logical_width
        py = (max(0.0, min(1000.0, float(norm_y))) / 1000.0) * seen.logical_height

        # 1. Check live window stack at target point (own window, blocked app, or window changed)
        if windows_now is not None:
            front_now, top_now = hit_at(px, py, windows_now)
            if (front_now and front_now.is_own) or (top_now and top_now.is_own):
                return GuardVerdict(
                    ok=False,
                    code="own_window",
                    message="Refused: voice-control's own window is at the target.",
                )
            for candidate in (front_now, top_now):
                if candidate is not None and is_blocked_bundle_id(bundle_resolver(candidate.pid)):
                    return GuardVerdict(
                        ok=False,
                        code="blocked_app",
                        message="Refused: this app is off limits for automated control.",
                    )
            if seen.windows:
                seen_non_own = [w for w in seen.windows if not w.is_own]
                front_then, top_then = hit_at(px, py, seen_non_own)
                # Compare window IDs (ignoring bounds jitter on same window)
                then_ids = (
                    front_then.window_id if front_then else None,
                    top_then.window_id if top_then else None,
                )
                now_ids = (
                    front_now.window_id if front_now else None,
                    top_now.window_id if top_now else None,
                )
                if then_ids != now_ids:
                    return GuardVerdict(
                        ok=False,
                        code="window_changed",
                        message="Refused: another window appeared at the target; look at the new image.",
                    )

        # 2. Check display geometry & 72x32 local pixel patch against latest frame in memory
        if latest is not None and latest.frame_id != seen.frame_id:
            if (
                abs(latest.logical_width - seen.logical_width) > 1.0
                or abs(latest.logical_height - seen.logical_height) > 1.0
            ):
                return GuardVerdict(
                    ok=False,
                    code="display_changed",
                    message="Refused: the display geometry changed; look at the new image.",
                )
            frac = self.changed_fraction(seen.raw_rgb, latest.raw_rgb, norm_x, norm_y)
            if frac is not None and frac > self.MAX_CHANGED_FRACTION:
                return GuardVerdict(
                    ok=False,
                    code="stale",
                    message=f"Refused: the screen changed at the target ({frac:.0%} patch diff); look at the new image.",
                    changed_fraction=frac,
                )
            return GuardVerdict(ok=True, changed_fraction=frac or 0.0)

        return GuardVerdict(ok=True)

    def check_keyboard(
        self,
        *,
        seen: Observation | None,
        frontmost_pid: int | None,
        frontmost_bundle_id: str,
        windows_now: tuple[WindowStamp, ...] | list[WindowStamp] | None = None,
        secure_input: bool = False,
        own_pid: int | None = None,
    ) -> GuardVerdict:
        """Validate keyboard focus before typing or sending shortcuts."""
        if secure_input:
            return GuardVerdict(
                ok=False,
                code="password",
                message="Refused: password entry (secure input) is active; the user must type this.",
            )
        if is_blocked_bundle_id(frontmost_bundle_id):
            return GuardVerdict(
                ok=False,
                code="blocked_app",
                message="Refused: this app is off limits for automated input.",
            )
        pid_self = os.getpid() if own_pid is None else own_pid
        if frontmost_pid is not None and frontmost_pid == pid_self:
            return GuardVerdict(
                ok=False,
                code="own_window",
                message="Refused: voice-control has keyboard focus; click the target app first.",
            )
        if seen is not None and seen.frontmost_pid is not None and frontmost_pid is not None:
            if frontmost_pid != seen.frontmost_pid:
                return GuardVerdict(
                    ok=False,
                    code="focus_changed",
                    message="Refused: another app came to the front since the screenshot; look at the new image.",
                )
            if windows_now is not None and seen.windows:
                seen_ids = {w.window_id for w in seen.windows}
                for w in windows_now:
                    if w.pid == frontmost_pid and not w.is_own and w.window_id not in seen_ids:
                        return GuardVerdict(
                            ok=False,
                            code="window_changed",
                            message="Refused: a new window or dialog opened in front; look at the new image.",
                        )
        return GuardVerdict(ok=True)
