"""Stripped-down revocable execution gate and hard-line safety policy (adapted from Open Voice Cursor)."""

from __future__ import annotations

import ctypes
import ctypes.util
import threading
from dataclasses import dataclass
from typing import Callable, Iterable, TypeVar

T = TypeVar("T")


# Hard-line blocked bundle IDs (password managers, auth prompts, system automation editors).
BLOCKED_BUNDLE_IDS: frozenset[str] = frozenset({
    "com.apple.scripteditor2",
    "com.apple.automator",
    "com.apple.keychainaccess",
    "com.apple.passwords",
    "com.1password.1password",
    "com.1password.1password-launcher",
    "com.agilebits.onepassword7",
    "com.bitwarden.desktop",
    "com.lastpass.lastpassmacdesktop",
    "com.apple.securityagent",
    "com.apple.loginwindow",
    "com.apple.localauthentication.uiagent",
    "com.apple.shortcuts",
    "com.apple.security.authorizationhost",
})

# Lowercased app display names corresponding to blocked apps (for open_app checks).
BLOCKED_APP_NAMES: frozenset[str] = frozenset({
    "1password",
    "keychain access",
    "passwords",
    "bitwarden",
    "lastpass",
    "script editor",
    "automator",
    "shortcuts",
    "securityagent",
    "loginwindow",
})

# Session-ending shortcuts (log out / lock screen) that leave the user unable to take over.
HARD_BLOCKED_CHORDS: frozenset[tuple[str, frozenset[str]]] = frozenset({
    ("q", frozenset({"cmd", "shift"})),
    ("q", frozenset({"cmd", "shift", "alt"})),
    ("q", frozenset({"cmd", "ctrl"})),
})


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


def is_blocked_bundle_id(bundle_id: str | None) -> bool:
    if not bundle_id:
        return False
    return bundle_id.strip().lower() in BLOCKED_BUNDLE_IDS


def is_blocked_app_name(app_name: str | None) -> bool:
    if not app_name:
        return False
    low = app_name.strip().lower()
    return low in BLOCKED_APP_NAMES or low in BLOCKED_BUNDLE_IDS


def is_hard_blocked_shortcut(key: str, modifiers: Iterable[str]) -> bool:
    norm_key = key.strip().lower()
    if norm_key == "esc":
        norm_key = "escape"
    norm_mods = frozenset(_canonical_modifier(m) for m in modifiers if m.strip())
    return (norm_key, norm_mods) in HARD_BLOCKED_CHORDS


_CARBON_LIB: ctypes.CDLL | None = None
_CARBON_CHECKED = False


def is_secure_input_enabled() -> bool:
    """Return True if macOS Secure Event Input (e.g. password field) is currently active."""
    global _CARBON_LIB, _CARBON_CHECKED
    if not _CARBON_CHECKED:
        _CARBON_CHECKED = True
        try:
            path = ctypes.util.find_library("Carbon")
            if path:
                lib = ctypes.CDLL(path)
                lib.IsSecureEventInputEnabled.restype = ctypes.c_bool
                _CARBON_LIB = lib
        except Exception:
            _CARBON_LIB = None
    if _CARBON_LIB is None:
        return False
    try:
        return bool(_CARBON_LIB.IsSecureEventInputEnabled())
    except Exception:
        return False


class ActionRejected(RuntimeError):
    """Raised when the execution gate or target guard refuses an action."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class GateSnapshot:
    epoch: int
    stopped: bool
    closed: bool
    holding_drag: bool


class ExecutionGate:
    """Monotonic generation gate synchronizing input posting with revocation and drag release.

    Adapted from Open Voice Cursor's LiveGate:
    - Every stop, takeover, or new voice turn increments `epoch` under one lock.
    - Input posting checks `epoch == current` and `not stopped` inside the same lock.
    - Any held mouse drag registers a `release_fn` that automatically fires on revocation.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._epoch: int = 0
        self._stopped: bool = False
        self._closed: bool = False
        self._release_drag: Callable[[], None] | None = None

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    @property
    def is_stopped(self) -> bool:
        with self._lock:
            return self._stopped or self._closed

    @property
    def is_holding(self) -> bool:
        with self._lock:
            return self._release_drag is not None

    def is_current(self, epoch: int | None) -> bool:
        if epoch is None:
            return not self.is_stopped
        with self._lock:
            return not self._closed and not self._stopped and self._epoch == epoch

    def snapshot(self) -> GateSnapshot:
        with self._lock:
            return GateSnapshot(
                epoch=self._epoch,
                stopped=self._stopped,
                closed=self._closed,
                holding_drag=self._release_drag is not None,
            )

    def advance(self, *, stop: bool = False) -> int:
        """Increment epoch, voiding all older queued/in-flight actions and releasing any held drag."""
        with self._lock:
            self._end_drag_locked()
            self._epoch += 1
            if stop:
                self._stopped = True
            return self._epoch

    def resume(self) -> int:
        """Clear stopped state for a new turn while advancing epoch so old-turn calls stay void."""
        with self._lock:
            self._end_drag_locked()
            self._epoch += 1
            self._stopped = False
            return self._epoch

    def close(self) -> None:
        """Permanently close the gate (e.g. session shutdown or capture loss)."""
        with self._lock:
            self._end_drag_locked()
            self._epoch += 1
            self._stopped = True
            self._closed = True

    def release_drag(self, *, epoch: int | None = None) -> None:
        """Explicitly release any held drag if still on `epoch` (or unconditionally if None)."""
        with self._lock:
            if epoch is None or epoch == self._epoch:
                self._end_drag_locked()

    def _end_drag_locked(self) -> None:
        rel = self._release_drag
        self._release_drag = None
        if rel is not None:
            try:
                rel()
            except Exception:
                pass

    def post_guarded(
        self,
        epoch: int | None,
        fn: Callable[[], T],
        *,
        drag_state: str = "none",
        release_fn: Callable[[], None] | None = None,
    ) -> T:
        """Run a fast native input post inside the gate lock after verifying epoch & stop state.

        `drag_state`:
          - "none": normal input (must not be holding a drag)
          - "down": starts a drag and registers `release_fn`
          - "move": continues a drag and updates `release_fn`
          - "up": ends a drag and clears `release_fn`
        """
        with self._lock:
            if self._closed or self._stopped:
                raise ActionRejected("stopped", "Action aborted: kill switch is active.")
            if epoch is not None and self._epoch != epoch:
                raise ActionRejected("superseded", "Action cancelled: superseded by a newer turn.")

            if drag_state in ("move", "up"):
                if self._release_drag is None:
                    raise ActionRejected("superseded", "Drag was already released or interrupted.")
            elif drag_state == "none":
                if self._release_drag is not None:
                    raise ActionRejected("held", "Mouse button is currently held; release it first.")

            if drag_state == "up":
                self._release_drag = None

            result = fn()

            if drag_state in ("down", "move"):
                self._release_drag = release_fn
            return result
