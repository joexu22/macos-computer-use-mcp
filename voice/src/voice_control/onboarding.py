"""Native macOS AppKit Onboarding & Settings window (adapted from Open Voice Cursor).

Provides:
- Step 1: Live macOS compatibility & permission checks (Screen Recording, Accessibility, Microphone)
          with one-click buttons to open the exact System Settings pane.
- Step 2: Changeable Gemini API key stored in macOS Keychain ("Check & Save" + "Forget Key"),
          model picker with dynamic thinking-level & voice compatibility controls.
- Step 3: Compatibility & safety toggles (Hands-Free, Dry-Run, Sensitive Confirmation, Mute SFX, Brain 2).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import subprocess
import threading
from typing import Any

from .config import Settings, is_deepseek_model
from .keystore import (
    ALL_THINKING_LEVELS,
    DEEPSEEK_KEYCHAIN_ACCOUNT,
    KEYCHAIN_ACCOUNT,
    MODEL_PROFILES,
    VOICE_CHOICES,
    clamp_thinking_level,
    delete_keychain_api_key,
    get_model_profile,
    load_keychain_api_key,
    save_keychain_api_key,
    save_preferences,
    verify_deepseek_api_key,
    verify_gemini_api_key,
)


SETTINGS_URLS: dict[str, str] = {
    "screen_recording": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
}

PERMISSION_META: tuple[tuple[str, str, str], ...] = (
    ("screen_recording", "Screen Recording", "Lets the assistant see your main display."),
    ("accessibility", "Accessibility", "Lets the assistant click, type, and read UI buttons."),
    ("microphone", "Microphone", "Lets you speak commands (optional for --text-only)."),
)


def _check_accessibility() -> bool:
    try:
        path = ctypes.util.find_library("ApplicationServices")
        if not path:
            return False
        lib = ctypes.cdll.LoadLibrary(path)
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(lib.AXIsProcessTrusted())
    except Exception:
        return False


def _check_screen_recording() -> bool:
    try:
        import Quartz

        fn = getattr(Quartz, "CGPreflightScreenCaptureAccess", None)
        if fn is not None:
            return bool(fn())
    except Exception:
        pass
    return False


def _check_microphone() -> bool:
    try:
        import sounddevice as sd

        dev = sd.query_devices(kind="input")
        return bool(dev and dev.get("name"))
    except Exception:
        return False


def check_macos_permissions() -> dict[str, bool]:
    """Non-prompting check of macOS permissions required by voice-control."""
    return {
        "screen_recording": _check_screen_recording(),
        "accessibility": _check_accessibility(),
        "microphone": _check_microphone(),
    }


def open_permission_settings(permission: str) -> bool:
    """Open the corresponding macOS System Settings Privacy pane."""
    url = SETTINGS_URLS.get(permission)
    if not url:
        return False
    try:
        proc = subprocess.run(["open", url], capture_output=True, text=True, timeout=3)
        return proc.returncode == 0
    except Exception:
        return False


def _install_edit_menu(app: Any) -> None:
    """Install a minimal macOS Edit menu so Cmd+V/C/X/A work in text fields."""
    import AppKit

    main_menu = AppKit.NSMenu.alloc().init()
    app_item = AppKit.NSMenuItem.alloc().init()
    main_menu.addItem_(app_item)
    app_menu = AppKit.NSMenu.alloc().init()
    app_menu.addItemWithTitle_action_keyEquivalent_("Quit", "terminate:", "q")
    app_item.setSubmenu_(app_menu)

    edit_item = AppKit.NSMenuItem.alloc().init()
    main_menu.addItem_(edit_item)
    edit_menu = AppKit.NSMenu.alloc().initWithTitle_("Edit")
    edit_menu.addItemWithTitle_action_keyEquivalent_("Cut", "cut:", "x")
    edit_menu.addItemWithTitle_action_keyEquivalent_("Copy", "copy:", "c")
    edit_menu.addItemWithTitle_action_keyEquivalent_("Paste", "paste:", "v")
    edit_menu.addItemWithTitle_action_keyEquivalent_("Select All", "selectAll:", "a")
    edit_item.setSubmenu_(edit_menu)
    app.setMainMenu_(main_menu)


def run_onboarding_window(settings: Settings) -> Settings | None:
    """Show the native macOS Onboarding & Settings window.

    Returns an updated `Settings` object when the user clicks Start Session,
    or `None` if the user cancels / closes the window.
    """
    import AppKit
    import Foundation
    import objc

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
    _install_edit_menu(app)

    win_w, win_h = 520.0, 690.0
    screen = AppKit.NSScreen.mainScreen()
    if screen is not None:
        sf = screen.visibleFrame()
        origin_x = sf.origin.x + (sf.size.width - win_w) / 2.0
        origin_y = sf.origin.y + (sf.size.height - win_h) / 2.0
    else:
        origin_x, origin_y = 200.0, 120.0

    style = (
        AppKit.NSWindowStyleMaskTitled
        | AppKit.NSWindowStyleMaskClosable
        | AppKit.NSWindowStyleMaskMiniaturizable
    )
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        Foundation.NSMakeRect(origin_x, origin_y, win_w, win_h),
        style,
        AppKit.NSBackingStoreBuffered,
        False,
    )
    window.setTitle_("Voice Control — Setup & Compatibility")
    try:
        dark = AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua)
        if dark is not None:
            window.setAppearance_(dark)
    except Exception:
        pass
    window.setBackgroundColor_(AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.10, 0.11, 0.14, 1.0))

    content = window.contentView()

    def _label(
        text: str,
        rect: tuple[float, float, float, float],
        *,
        size: float = 12.5,
        bold: bool = False,
        color: Any | None = None,
        wrap: bool = False,
    ) -> Any:
        lbl = AppKit.NSTextField.labelWithString_(text)
        lbl.setFrame_(Foundation.NSMakeRect(*rect))
        lbl.setFont_(
            AppKit.NSFont.boldSystemFontOfSize_(size)
            if bold
            else AppKit.NSFont.systemFontOfSize_(size)
        )
        if color is not None:
            lbl.setTextColor_(color)
        if wrap:
            lbl.setUsesSingleLineMode_(False)
            lbl.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)
            lbl.setMaximumNumberOfLines_(3)
        return lbl

    def _card(rect: tuple[float, float, float, float]) -> Any:
        box = AppKit.NSBox.alloc().initWithFrame_(Foundation.NSMakeRect(*rect))
        box.setBoxType_(AppKit.NSBoxCustom)
        box.setCornerRadius_(12.0)
        box.setBorderWidth_(1.0)
        box.setFillColor_(AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.15, 0.16, 0.20, 1.0))
        box.setBorderColor_(AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.28, 0.30, 0.36, 0.9))
        return box

    text_primary = AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.95, 1.0)
    text_secondary = AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.68, 1.0)
    color_ok = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.28, 0.86, 0.52, 1.0)
    color_err = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.98, 0.42, 0.42, 1.0)
    color_warn = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.98, 0.78, 0.30, 1.0)

    # Header
    content.addSubview_(_label("Voice Control", (22, win_h - 46, 360, 26), size=20.0, bold=True, color=text_primary))
    content.addSubview_(
        _label(
            "Say it. Voice Control does it on your Mac.",
            (22, win_h - 68, 460, 18),
            size=12.5,
            color=text_secondary,
        )
    )

    # State shared with delegate
    keychain_key = load_keychain_api_key() or ""
    deepseek_keychain_key = load_keychain_api_key(account=DEEPSEEK_KEYCHAIN_ACCOUNT) or ""
    env_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    deepseek_env_key = os.getenv("DEEPSEEK_API_KEY") or ""
    result_holder: dict[str, Settings | None] = {"settings": None}

    class SetupController(Foundation.NSObject):
        def init(self):
            self = objc.super(SetupController, self).init()
            if self is None:
                return None
            self.perm_labels: dict[str, Any] = {}
            self.perm_buttons: dict[str, Any] = {}
            self.key_field = None
            self.key_status = None
            self.check_btn = None
            self.forget_btn = None
            self.model_popup = None
            self.custom_model_field = None
            self.thinking_seg = None
            self.voice_popup = None
            self.compat_note = None
            self.cb_hands_free = None
            self.cb_dry_run = None
            self.cb_confirm = None
            self.cb_mute_sfx = None
            self.cb_two_brain = None
            self.start_btn = None
            self.checking = False
            return self

        def windowWillClose_(self, notification):
            app.stopModalWithCode_(0)

        def refreshPermissions_(self, sender):
            perms = check_macos_permissions()
            for key, title, _ in PERMISSION_META:
                granted = perms.get(key, False)
                lbl = self.perm_labels[key]
                btn = self.perm_buttons[key]
                if granted:
                    lbl.setStringValue_("✓ Allowed")
                    lbl.setTextColor_(color_ok)
                    btn.setHidden_(True)
                else:
                    lbl.setStringValue_("✗ Not allowed")
                    lbl.setTextColor_(color_err if key != "microphone" else color_warn)
                    btn.setHidden_(False)

        def openPermSettings_(self, sender):
            idx = int(sender.tag())
            if 0 <= idx < len(PERMISSION_META):
                open_permission_settings(PERMISSION_META[idx][0])

        def _selected_model_id(self) -> str:
            idx = int(self.model_popup.indexOfSelectedItem())
            if 0 <= idx < len(MODEL_PROFILES):
                return MODEL_PROFILES[idx].id
            custom = str(self.custom_model_field.stringValue() or "").strip()
            return custom or MODEL_PROFILES[0].id

        def _is_deepseek_selected(self) -> bool:
            return is_deepseek_model(self._selected_model_id())

        def _resolved_api_key(self) -> str:
            typed = str(self.key_field.stringValue() or "").strip()
            if typed:
                return typed
            if self._is_deepseek_selected():
                return (
                    load_keychain_api_key(account=DEEPSEEK_KEYCHAIN_ACCOUNT)
                    or deepseek_env_key
                    or settings.deepseek_api_key
                    or ""
                )
            return load_keychain_api_key() or env_key or settings.api_key or ""

        def modelChanged_(self, sender):
            idx = int(self.model_popup.indexOfSelectedItem())
            is_other = idx >= len(MODEL_PROFILES)
            self.custom_model_field.setHidden_(not is_other)
            model_id = self._selected_model_id()
            prof = get_model_profile(model_id)
            is_ds = prof.transport == "deepseek"

            # Enable only compatible thinking levels
            for i, lvl in enumerate(ALL_THINKING_LEVELS):
                supported = lvl in prof.thinking_levels
                self.thinking_seg.setEnabled_forSegment_(supported, i)
            cur_idx = int(self.thinking_seg.selectedSegment())
            cur_lvl = ALL_THINKING_LEVELS[cur_idx] if 0 <= cur_idx < len(ALL_THINKING_LEVELS) else "low"
            clamped = clamp_thinking_level(model_id, cur_lvl)
            if prof.thinking_levels and clamped in ALL_THINKING_LEVELS:
                self.thinking_seg.setSelectedSegment_(ALL_THINKING_LEVELS.index(clamped))
            self.thinking_seg.setEnabled_(bool(prof.thinking_levels))

            self.voice_popup.setEnabled_(prof.supports_voice_picker)
            self.compat_note.setStringValue_(prof.note)

            # Update API key placeholder & status for active provider
            kc = load_keychain_api_key(
                account=DEEPSEEK_KEYCHAIN_ACCOUNT if is_ds else KEYCHAIN_ACCOUNT
            )
            env_active = deepseek_env_key if is_ds else env_key
            prov_name = "DeepSeek" if is_ds else "Gemini"
            env_var = "DEEPSEEK_API_KEY" if is_ds else "GEMINI_API_KEY"
            if kc:
                self.key_field.setPlaceholderString_(f"{prov_name} key in Keychain (paste to replace)")
                self.key_status.setStringValue_(f"✓ {prov_name} API key loaded from macOS Keychain.")
                self.key_status.setTextColor_(color_ok)
                self.forget_btn.setHidden_(False)
            elif env_active:
                self.key_field.setPlaceholderString_(f"Using {env_var} env (paste to override)")
                self.key_status.setStringValue_(f"✓ Using {env_var} from environment.")
                self.key_status.setTextColor_(color_ok)
                self.forget_btn.setHidden_(True)
            else:
                self.key_field.setPlaceholderString_(f"Paste {prov_name} API key (saved in Keychain)")
                self.key_status.setStringValue_(f"No {prov_name} API key set yet. Paste one above.")
                self.key_status.setTextColor_(color_warn)
                self.forget_btn.setHidden_(True)

        def checkAndSaveKey_(self, sender):
            if self.checking:
                return
            is_ds = self._is_deepseek_selected()
            prov_name = "DeepSeek" if is_ds else "Gemini"
            key_to_check = self._resolved_api_key()
            if not key_to_check:
                self.key_status.setStringValue_(f"Paste a {prov_name} API key first.")
                self.key_status.setTextColor_(color_err)
                return
            self.checking = True
            self.check_btn.setEnabled_(False)
            self.key_status.setStringValue_(f"Checking key with {prov_name}...")
            self.key_status.setTextColor_(text_secondary)
            typed_now = str(self.key_field.stringValue() or "").strip()
            account = DEEPSEEK_KEYCHAIN_ACCOUNT if is_ds else KEYCHAIN_ACCOUNT

            def _worker() -> None:
                ok, msg = (
                    verify_deepseek_api_key(key_to_check, base_url=settings.deepseek_base_url)
                    if is_ds
                    else verify_gemini_api_key(key_to_check)
                )
                saved = False
                if ok and typed_now:
                    saved = save_keychain_api_key(typed_now, account=account)

                def _finish() -> None:
                    self.checking = False
                    self.check_btn.setEnabled_(True)
                    if ok:
                        if saved:
                            self.key_status.setStringValue_(f"✓ {msg} Saved in Keychain.")
                            self.forget_btn.setHidden_(False)
                        else:
                            self.key_status.setStringValue_(f"✓ {msg}")
                        self.key_status.setTextColor_(color_ok)
                    else:
                        self.key_status.setStringValue_(f"✗ {msg}")
                        self.key_status.setTextColor_(color_err)

                Foundation.NSOperationQueue.mainQueue().addOperationWithBlock_(_finish)

            threading.Thread(target=_worker, daemon=True).start()

        def forgetKey_(self, sender):
            is_ds = self._is_deepseek_selected()
            account = DEEPSEEK_KEYCHAIN_ACCOUNT if is_ds else KEYCHAIN_ACCOUNT
            delete_keychain_api_key(account=account)
            self.key_field.setStringValue_("")
            self.forget_btn.setHidden_(True)
            env_active = deepseek_env_key if is_ds else env_key
            env_var = "DEEPSEEK_API_KEY" if is_ds else "GEMINI_API_KEY"
            if env_active:
                self.key_status.setStringValue_(f"Keychain key removed (still using {env_var} env).")
                self.key_status.setTextColor_(color_warn)
            else:
                self.key_status.setStringValue_("Keychain key removed. Paste a key to connect.")
                self.key_status.setTextColor_(text_secondary)

        def cancelClicked_(self, sender):
            result_holder["settings"] = None
            window.orderOut_(None)
            app.stopModalWithCode_(0)

        def startClicked_(self, sender):
            is_ds = self._is_deepseek_selected()
            prov_name = "DeepSeek" if is_ds else "Gemini"
            resolved_key = self._resolved_api_key()
            if not resolved_key:
                self.key_status.setStringValue_(f"✗ Enter a {prov_name} API key before starting.")
                self.key_status.setTextColor_(color_err)
                return

            typed = str(self.key_field.stringValue() or "").strip()
            if typed:
                save_keychain_api_key(
                    typed, account=DEEPSEEK_KEYCHAIN_ACCOUNT if is_ds else KEYCHAIN_ACCOUNT
                )

            model_id = self._selected_model_id()
            seg_idx = int(self.thinking_seg.selectedSegment())
            raw_thinking = (
                ALL_THINKING_LEVELS[seg_idx]
                if 0 <= seg_idx < len(ALL_THINKING_LEVELS)
                else settings.thinking_level
            )
            thinking = clamp_thinking_level(model_id, raw_thinking)
            voice_name = str(self.voice_popup.titleOfSelectedItem() or settings.voice_name)

            hands_free = bool(self.cb_hands_free.state() == AppKit.NSControlStateValueOn)
            dry_run = bool(self.cb_dry_run.state() == AppKit.NSControlStateValueOn)
            confirm_sensitive = bool(self.cb_confirm.state() == AppKit.NSControlStateValueOn)
            mute_sfx = bool(self.cb_mute_sfx.state() == AppKit.NSControlStateValueOn)
            two_brain = bool(self.cb_two_brain.state() == AppKit.NSControlStateValueOn)

            save_preferences(
                {
                    "model": model_id,
                    "thinking_level": thinking,
                    "voice_name": voice_name,
                    "hands_free": hands_free,
                    "dry_run": dry_run,
                    "confirm_sensitive": confirm_sensitive,
                    "mute_sfx": mute_sfx,
                    "two_brain": two_brain,
                    "fps": settings.fps,
                }
            )

            updated = Settings(
                api_key=settings.api_key if is_ds else resolved_key,
                deepseek_api_key=resolved_key if is_ds else settings.deepseek_api_key,
                deepseek_base_url=settings.deepseek_base_url,
                model=model_id,
                planner_model=settings.planner_model,
                planner_max_steps=settings.planner_max_steps,
                voice_name=voice_name,
                thinking_level=thinking,
                fps=settings.fps,
                max_frame_width=settings.max_frame_width,
                jpeg_quality=settings.jpeg_quality,
                input_sample_rate=settings.input_sample_rate,
                output_sample_rate=settings.output_sample_rate,
                audio_chunk_ms=settings.audio_chunk_ms,
                dry_run=dry_run,
                confirm_sensitive=confirm_sensitive,
                full_access=settings.full_access,
                double_esc_window_s=settings.double_esc_window_s,
                hands_free=hands_free,
                two_brain=two_brain,
                vad_rms_threshold=settings.vad_rms_threshold,
                vad_silence_ms=settings.vad_silence_ms,
                mute_sfx=mute_sfx,
            )
            result_holder["settings"] = updated
            window.orderOut_(None)
            app.stopModalWithCode_(1)

    ctrl = SetupController.alloc().init()
    window.setDelegate_(ctrl)

    # ------------------------------------------------------------------
    # Card 1: Allow Mac Access (Permissions & Compatibility)
    # ------------------------------------------------------------------
    card1 = _card((20, win_h - 222, win_w - 40, 144))
    c1 = card1.contentView()
    c1.addSubview_(_label("1 · Allow Mac Access", (12, 114, 260, 20), size=13.5, bold=True, color=text_primary))

    refresh_btn = AppKit.NSButton.buttonWithTitle_target_action_("Refresh", ctrl, "refreshPermissions:")
    refresh_btn.setFrame_(Foundation.NSMakeRect(390, 110, 74, 24))
    refresh_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
    c1.addSubview_(refresh_btn)

    row_y = 82.0
    for idx, (perm_key, title, purpose) in enumerate(PERMISSION_META):
        c1.addSubview_(_label(title, (14, row_y + 10, 140, 16), size=12.5, bold=True, color=text_primary))
        c1.addSubview_(_label(purpose, (14, row_y - 4, 260, 14), size=10.5, color=text_secondary))
        status_lbl = _label("Checking...", (278, row_y + 4, 92, 16), size=11.5, bold=True, color=text_secondary)
        c1.addSubview_(status_lbl)
        open_btn = AppKit.NSButton.buttonWithTitle_target_action_("Open Settings", ctrl, "openPermSettings:")
        open_btn.setTag_(idx)
        open_btn.setFrame_(Foundation.NSMakeRect(368, row_y, 98, 24))
        open_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
        c1.addSubview_(open_btn)
        ctrl.perm_labels[perm_key] = status_lbl
        ctrl.perm_buttons[perm_key] = open_btn
        row_y -= 34.0
    content.addSubview_(card1)

    # ------------------------------------------------------------------
    # Card 2: Connect a Model (Changeable API Key + Model Compatibility)
    # ------------------------------------------------------------------
    card2 = _card((20, win_h - 456, win_w - 40, 222))
    c2 = card2.contentView()
    c2.addSubview_(_label("2 · Connect a Model & API Key", (12, 192, 320, 20), size=13.5, bold=True, color=text_primary))

    c2.addSubview_(_label("API Key", (14, 162, 62, 18), size=12.0, color=text_secondary))
    key_field = AppKit.NSSecureTextField.alloc().initWithFrame_(Foundation.NSMakeRect(76, 158, 264, 24))
    if keychain_key:
        key_field.setPlaceholderString_("Saved in Keychain (paste to replace)")
    elif env_key:
        key_field.setPlaceholderString_("Using GEMINI_API_KEY env (paste to override)")
    else:
        key_field.setPlaceholderString_("Paste Gemini API key (saved in Keychain)")
    c2.addSubview_(key_field)
    ctrl.key_field = key_field

    check_btn = AppKit.NSButton.buttonWithTitle_target_action_("Check & Save", ctrl, "checkAndSaveKey:")
    check_btn.setFrame_(Foundation.NSMakeRect(346, 156, 118, 26))
    check_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
    c2.addSubview_(check_btn)
    ctrl.check_btn = check_btn

    initial_key_msg = (
        "✓ API key loaded from macOS Keychain."
        if keychain_key
        else "✓ Using GEMINI_API_KEY from environment."
        if env_key or settings.api_key
        else "No API key set yet. Paste one above."
    )
    key_status = _label(
        initial_key_msg,
        (76, 136, 290, 16),
        size=11.0,
        color=color_ok if (keychain_key or env_key or settings.api_key) else color_warn,
    )
    c2.addSubview_(key_status)
    ctrl.key_status = key_status

    forget_btn = AppKit.NSButton.buttonWithTitle_target_action_("Forget Key", ctrl, "forgetKey:")
    forget_btn.setFrame_(Foundation.NSMakeRect(374, 130, 90, 22))
    forget_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
    forget_btn.setHidden_(not bool(keychain_key))
    c2.addSubview_(forget_btn)
    ctrl.forget_btn = forget_btn

    # Model picker
    c2.addSubview_(_label("Model", (14, 102, 62, 18), size=12.0, color=text_secondary))
    model_popup = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
        Foundation.NSMakeRect(76, 98, 250, 26), False
    )
    for prof in MODEL_PROFILES:
        model_popup.addItemWithTitle_(prof.name)
    model_popup.addItemWithTitle_("Other…")
    model_popup.setTarget_(ctrl)
    model_popup.setAction_("modelChanged:")
    c2.addSubview_(model_popup)
    ctrl.model_popup = model_popup

    custom_field = AppKit.NSTextField.alloc().initWithFrame_(Foundation.NSMakeRect(332, 99, 132, 24))
    custom_field.setPlaceholderString_("model-id")
    custom_field.setHidden_(True)
    c2.addSubview_(custom_field)
    ctrl.custom_model_field = custom_field

    matched_idx = next((i for i, p in enumerate(MODEL_PROFILES) if p.id == settings.model), None)
    if matched_idx is not None:
        model_popup.selectItemAtIndex_(matched_idx)
    else:
        model_popup.selectItemAtIndex_(len(MODEL_PROFILES))
        custom_field.setStringValue_(settings.model)
        custom_field.setHidden_(False)

    # Thinking level segmented control
    c2.addSubview_(_label("Thinking", (14, 66, 62, 18), size=12.0, color=text_secondary))
    thinking_seg = AppKit.NSSegmentedControl.alloc().initWithFrame_(Foundation.NSMakeRect(76, 62, 232, 24))
    thinking_seg.setSegmentCount_(len(ALL_THINKING_LEVELS))
    for i, lvl in enumerate(ALL_THINKING_LEVELS):
        thinking_seg.setLabel_forSegment_(lvl.capitalize(), i)
        thinking_seg.setWidth_forSegment_(56.0, i)
    cur_t = clamp_thinking_level(settings.model, settings.thinking_level)
    if cur_t in ALL_THINKING_LEVELS:
        thinking_seg.setSelectedSegment_(ALL_THINKING_LEVELS.index(cur_t))
    c2.addSubview_(thinking_seg)
    ctrl.thinking_seg = thinking_seg

    # Voice picker
    c2.addSubview_(_label("Voice", (318, 66, 42, 18), size=12.0, color=text_secondary))
    voice_popup = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
        Foundation.NSMakeRect(360, 62, 104, 24), False
    )
    for v in VOICE_CHOICES:
        voice_popup.addItemWithTitle_(v)
    if settings.voice_name in VOICE_CHOICES:
        voice_popup.selectItemWithTitle_(settings.voice_name)
    c2.addSubview_(voice_popup)
    ctrl.voice_popup = voice_popup

    compat_note = _label("", (14, 12, 448, 40), size=11.0, color=text_secondary, wrap=True)
    c2.addSubview_(compat_note)
    ctrl.compat_note = compat_note
    content.addSubview_(card2)

    # ------------------------------------------------------------------
    # Card 3: Compatibility & Safety Settings
    # ------------------------------------------------------------------
    card3 = _card((20, win_h - 614, win_w - 40, 146))
    c3 = card3.contentView()
    c3.addSubview_(_label("3 · Compatibility & Safety Settings", (12, 118, 320, 20), size=13.5, bold=True, color=text_primary))

    def _checkbox(title: str, rect: tuple[float, float, float, float], checked: bool) -> Any:
        cb = AppKit.NSButton.checkboxWithTitle_target_action_(title, None, None)
        cb.setFrame_(Foundation.NSMakeRect(*rect))
        cb.setState_(AppKit.NSControlStateValueOn if checked else AppKit.NSControlStateValueOff)
        return cb

    ctrl.cb_hands_free = _checkbox("Start in Hands-Free / Open-Mic mode", (14, 92, 340, 20), settings.hands_free)
    ctrl.cb_dry_run = _checkbox("Dry-Run mode (preview actions, never click/type)", (14, 70, 380, 20), settings.dry_run)
    ctrl.cb_confirm = _checkbox("Confirm sensitive shortcuts & shell commands", (14, 48, 360, 20), settings.confirm_sensitive)
    ctrl.cb_mute_sfx = _checkbox("Mute UI sound effects", (14, 26, 200, 20), settings.mute_sfx)
    ctrl.cb_two_brain = _checkbox("Enable Brain 2 planner (--two-brain)", (230, 26, 240, 20), settings.two_brain)
    for cb in (ctrl.cb_hands_free, ctrl.cb_dry_run, ctrl.cb_confirm, ctrl.cb_mute_sfx, ctrl.cb_two_brain):
        c3.addSubview_(cb)

    c3.addSubview_(
        _label(
            "Controls: Hold ⌃⌥⌘ to talk  ·  ⌃⌥⌘ Space = persistent  ·  Esc×2 = instant stop",
            (14, 6, 450, 15),
            size=10.5,
            color=text_secondary,
        )
    )
    content.addSubview_(card3)

    # ------------------------------------------------------------------
    # Footer: Disclosure + Cancel / Start Session
    # ------------------------------------------------------------------
    content.addSubview_(
        _label(
            "Clicks and types on your Mac. Double-tap Esc anytime to stop. Screen & voice go to Google Gemini, billed to your API key.",
            (22, 42, 476, 30),
            size=10.5,
            color=text_secondary,
            wrap=True,
        )
    )

    cancel_btn = AppKit.NSButton.buttonWithTitle_target_action_("Cancel", ctrl, "cancelClicked:")
    cancel_btn.setFrame_(Foundation.NSMakeRect(20, 10, 96, 28))
    cancel_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
    content.addSubview_(cancel_btn)

    start_btn = AppKit.NSButton.buttonWithTitle_target_action_("Start Session", ctrl, "startClicked:")
    start_btn.setFrame_(Foundation.NSMakeRect(360, 10, 140, 28))
    start_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
    content.addSubview_(start_btn)
    ctrl.start_btn = start_btn

    # Initial sync of permissions and model compatibility
    ctrl.refreshPermissions_(None)
    ctrl.modelChanged_(None)

    window.makeKeyAndOrderFront_(None)
    app.activateIgnoringOtherApps_(True)
    app.runModalForWindow_(window)

    return result_holder["settings"]
