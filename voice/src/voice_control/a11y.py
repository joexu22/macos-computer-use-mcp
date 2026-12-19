"""macOS Accessibility (AXUIElement) UI tree inspector for pixel-accurate element targeting."""

from __future__ import annotations

import collections
from dataclasses import dataclass
import os
import threading
import time

import AppKit
import ApplicationServices as AS
import Quartz


_AX_WAKE_LOCK = threading.Lock()
_AX_WOKEN_PIDS: set[int] = set()


def _is_chromium_embedded(pid: int) -> bool:
    """Return True if the running app ships Chromium Embedded Framework (e.g. Spotify)."""
    try:
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        if app is None:
            return False
        bundle_url = app.bundleURL()
        if bundle_url is None:
            return False
        cef_path = os.path.join(
            str(bundle_url.path()),
            "Contents",
            "Frameworks",
            "Chromium Embedded Framework.framework",
        )
        return os.path.exists(cef_path)
    except Exception:
        return False


def wake_accessibility_tree(pid: int, *, own_pid: int | None = None) -> bool:
    """One-shot per-PID Accessibility wake for Electron/CEF apps (adapted from Open Voice Cursor).

    Returns True if this call issued the wake request, False if already woken or skipped.
    """
    self_pid = os.getpid() if own_pid is None else own_pid
    if pid <= 0 or pid == self_pid:
        return False
    with _AX_WAKE_LOCK:
        if pid in _AX_WOKEN_PIDS:
            return False
        _AX_WOKEN_PIDS.add(pid)

    try:
        app_el = AS.AXUIElementCreateApplication(int(pid))
        try:
            AS.AXUIElementSetMessagingTimeout(app_el, 0.25)
        except Exception:
            pass
        err = AS.AXUIElementSetAttributeValue(app_el, "AXManualAccessibility", True)
        if _is_chromium_embedded(pid):
            enh_err = AS.AXUIElementSetAttributeValue(app_el, "AXEnhancedUserInterface", True)
            if enh_err in (-25204, -25211):  # kAXErrorCannotComplete, kAXErrorAPIDisabled
                err = enh_err
        if err in (-25204, -25211):
            with _AX_WAKE_LOCK:
                _AX_WOKEN_PIDS.discard(pid)
            return False
        return True
    except Exception:
        with _AX_WAKE_LOCK:
            _AX_WOKEN_PIDS.discard(pid)
        return False


def _logical_screen_size() -> tuple[float, float]:
    bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return float(bounds.size.width), float(bounds.size.height)


INTERACTIVE_ROLES: set[str] = {
    "AXButton",
    "AXLink",
    "AXTextField",
    "AXTextArea",
    "AXSearchField",
    "AXComboBox",
    "AXCheckBox",
    "AXRadioButton",
    "AXPopUpButton",
    "AXMenuButton",
    "AXMenuItem",
    "AXTab",
    "AXTabButton",
    "AXSlider",
    "AXDisclosureTriangle",
    "AXIncrementor",
}


@dataclass(frozen=True)
class UIElementInfo:
    role: str
    label: str
    cx: int
    cy: int
    w: int
    h: int
    value_preview: str = ""


def _ax_attr(el, attr: str):
    err, val = AS.AXUIElementCopyAttributeValue(el, attr, None)
    return val if err == 0 else None


def _ax_point_and_size(el) -> tuple[float, float, float, float] | None:
    pos_val = _ax_attr(el, "AXPosition")
    size_val = _ax_attr(el, "AXSize")
    if pos_val is None or size_val is None:
        return None
    ok_p, pt = AS.AXValueGetValue(pos_val, AS.kAXValueCGPointType, None)
    ok_s, sz = AS.AXValueGetValue(size_val, AS.kAXValueCGSizeType, None)
    if not (ok_p and ok_s):
        return None
    return float(pt.x), float(pt.y), float(sz.width), float(sz.height)


def inspect_frontmost_ui(
    *,
    query: str = "",
    max_elements: int = 55,
    max_nodes: int = 500,
    max_depth: int = 9,
    time_budget_s: float = 0.35,
) -> tuple[str, list[UIElementInfo]]:
    """Return (header, elements) for the frontmost macOS app's focused window."""
    front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    if front is None:
        return "No frontmost application", []

    app_name = str(front.localizedName() or "Unknown")
    pid = int(front.processIdentifier())
    wake_accessibility_tree(pid)
    app_el = AS.AXUIElementCreateApplication(pid)
    try:
        AS.AXUIElementSetMessagingTimeout(app_el, 0.25)
    except Exception:
        pass
    win = _ax_attr(app_el, "AXFocusedWindow")
    if win is None:
        wins = _ax_attr(app_el, "AXWindows")
        win = wins[0] if wins and len(wins) > 0 else None
    if win is None:
        return f"App: {app_name} (no accessible window)", []

    win_title = str(_ax_attr(win, "AXTitle") or "")
    header = f"Frontmost: {app_name}" + (f" — {win_title}" if win_title else "")

    sw, sh = _logical_screen_size()
    q_low = query.strip().lower()
    deadline = time.monotonic() + time_budget_s

    results: list[UIElementInfo] = []
    seen_coords: set[tuple[str, str, int, int]] = set()
    queue_bfs: collections.deque[tuple[object, int]] = collections.deque([(win, 0)])
    visited = 0

    while queue_bfs and visited < max_nodes and len(results) < max_elements:
        if time.monotonic() > deadline:
            break
        el, depth = queue_bfs.popleft()
        visited += 1

        role = str(_ax_attr(el, "AXRole") or "")
        if role in INTERACTIVE_ROLES:
            rect = _ax_point_and_size(el)
            if rect is not None:
                x, y, w, h = rect
                if w >= 6 and h >= 6 and (x + w) > 0 and (y + h) > 0 and x < sw and y < sh:
                    title = str(_ax_attr(el, "AXTitle") or "").strip()
                    desc = str(_ax_attr(el, "AXDescription") or "").strip()
                    help_txt = str(_ax_attr(el, "AXHelp") or "").strip()
                    placeholder = str(_ax_attr(el, "AXPlaceholderValue") or "").strip()
                    label = title or desc or placeholder or help_txt

                    val_raw = _ax_attr(el, "AXValue")
                    val_str = ""
                    if isinstance(val_raw, str):
                        val_str = val_raw.strip()[:40]

                    cx = int(round(max(0.0, min(1000.0, ((x + w / 2.0) / max(1.0, sw)) * 1000.0))))
                    cy = int(round(max(0.0, min(1000.0, ((y + h / 2.0) / max(1.0, sh)) * 1000.0))))
                    nw = int(round((w / max(1.0, sw)) * 1000.0))
                    nh = int(round((h / max(1.0, sh)) * 1000.0))

                    haystack = f"{role} {label} {val_str}".lower()
                    if (not q_low or q_low in haystack) and (label or role in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox")):
                        dedup_key = (role, label, cx // 4, cy // 4)
                        if dedup_key not in seen_coords:
                            seen_coords.add(dedup_key)
                            results.append(UIElementInfo(role, label[:60], cx, cy, nw, nh, val_str))

        if depth < max_depth:
            children = _ax_attr(el, "AXChildren")
            if children:
                for child in children[:60]:
                    queue_bfs.append((child, depth + 1))

    return header, results


def format_frontmost_ui(query: str = "", max_elements: int = 45) -> str:
    """Return a compact, high-signal text summary of clickable UI elements and exact (x, y) centers."""
    try:
        header, elems = inspect_frontmost_ui(query=query, max_elements=max_elements)
    except Exception as exc:
        return f"Accessibility inspection error: {exc}"

    if not elems:
        return f"{header}\n(no interactive elements found — use the 0..1000 screenshot grid)"

    lines = [header, "Interactive UI elements (exact normalized 0..1000 centers):"]
    for e in elems:
        lbl = f'"{e.label}"' if e.label else "(unlabeled)"
        val = f' value="{e.value_preview}"' if e.value_preview else ""
        lines.append(f"- [{e.role}] {lbl}{val} @ ({e.cx}, {e.cy}) size={e.w}x{e.h}")
    return "\n".join(lines)


_SOM_LOCK = threading.Lock()
_SOM_ELEMENTS: dict[int, UIElementInfo] = {}


def capture_som_elements(max_elements: int = 40, time_budget_s: float = 0.22) -> dict[int, UIElementInfo]:
    """Capture interactive UI elements for the frontmost window and store 1-based SoM IDs."""
    try:
        _, elems = inspect_frontmost_ui(max_elements=max_elements, time_budget_s=time_budget_s)
    except Exception:
        elems = []
    mapping = {idx: el for idx, el in enumerate(elems, start=1)}
    with _SOM_LOCK:
        _SOM_ELEMENTS.clear()
        _SOM_ELEMENTS.update(mapping)
    return mapping


def get_som_element(element_id: int) -> UIElementInfo | None:
    with _SOM_LOCK:
        return _SOM_ELEMENTS.get(int(element_id))


def list_som_ids() -> list[int]:
    with _SOM_LOCK:
        return sorted(_SOM_ELEMENTS.keys())
