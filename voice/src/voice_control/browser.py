"""Direct macOS browser control (Safari & Google Chrome) via AppleScript."""

from __future__ import annotations

import subprocess

from .actions import SafetyController


SUPPORTED_BROWSERS = ("Google Chrome", "Safari")


def _resolve_browser(browser: str | None, active_app: str = "") -> str:
    if browser:
        b = browser.strip().lower()
        if "safari" in b:
            return "Safari"
        if "chrome" in b:
            return "Google Chrome"
    if "safari" in active_app.lower():
        return "Safari"
    return "Google Chrome"


def _escape_as(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def browser_navigate(
    safety: SafetyController,
    url: str,
    *,
    browser: str | None = None,
    new_tab: bool = False,
    active_app: str = "",
) -> str:
    """Navigate the active tab (or open a new tab) in Safari or Google Chrome and focus it."""
    u = url.strip()
    if not (u.startswith("https://") or u.startswith("http://")):
        return "Refused: browser_navigate only allows http:// or https:// URLs."
    app = _resolve_browser(browser, active_app)
    ok, msg = safety.check_allowed(f"browser_navigate({u!r}, browser={app!r}, new_tab={new_tab})")
    if not ok:
        return msg

    eu = _escape_as(u)
    if app == "Safari":
        if new_tab:
            script = (
                'tell application "Safari"\n'
                "  activate\n"
                "  if (count of windows) = 0 then make new document\n"
                f'  tell front window to set current tab to (make new tab with properties {{URL:"{eu}"}})\n'
                "end tell"
            )
        else:
            script = (
                'tell application "Safari"\n'
                "  activate\n"
                "  if (count of windows) = 0 then\n"
                f'    make new document with properties {{URL:"{eu}"}}\n'
                "  else\n"
                f'    set URL of current tab of front window to "{eu}"\n'
                "  end if\n"
                "end tell"
            )
    else:
        if new_tab:
            script = (
                'tell application "Google Chrome"\n'
                "  activate\n"
                "  if (count of windows) = 0 then make new window\n"
                f'  tell front window to make new tab with properties {{URL:"{eu}"}}\n'
                "end tell"
            )
        else:
            script = (
                'tell application "Google Chrome"\n'
                "  activate\n"
                "  if (count of windows) = 0 then make new window\n"
                f'  set URL of active tab of front window to "{eu}"\n'
                "end tell"
            )

    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=6)
    if proc.returncode != 0:
        return f"Failed to navigate {app}: {proc.stderr.strip()}"
    action = "Opened new tab" if new_tab else "Navigated active tab"
    return f"{action} in {app} to {u}."


def browser_list_tabs(browser: str | None = None, active_app: str = "") -> str:
    """List open tab titles & URLs in Safari or Google Chrome."""
    app = _resolve_browser(browser, active_app)
    if app == "Safari":
        script = (
            'tell application "Safari"\n'
            '  if not running or (count of windows) = 0 then return "(no open Safari windows)"\n'
            '  set out to ""\n'
            "  set idx to 1\n"
            "  repeat with t in tabs of front window\n"
            '    set out to out & idx & ". " & (name of t) & " | " & (URL of t) & linefeed\n'
            "    set idx to idx + 1\n"
            "    if idx > 25 then exit repeat\n"
            "  end repeat\n"
            "  return out\n"
            "end tell"
        )
    else:
        script = (
            'tell application "Google Chrome"\n'
            '  if not running or (count of windows) = 0 then return "(no open Chrome windows)"\n'
            '  set out to ""\n'
            "  set idx to 1\n"
            "  repeat with t in tabs of front window\n"
            '    set out to out & idx & ". " & (title of t) & " | " & (URL of t) & linefeed\n'
            "    set idx to idx + 1\n"
            "    if idx > 25 then exit repeat\n"
            "  end repeat\n"
            "  return out\n"
            "end tell"
        )

    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=5)
    if proc.returncode != 0:
        return f"Could not list tabs in {app}: {proc.stderr.strip()}"
    text = proc.stdout.strip()
    return f"{app} tabs:\n{text}" if text else f"{app}: no open tabs."


def browser_switch_tab(
    safety: SafetyController,
    query: str,
    *,
    browser: str | None = None,
    active_app: str = "",
) -> str:
    """Switch to the first open tab in Safari or Google Chrome matching query (title or URL)."""
    q = query.strip()
    if not q:
        return "Query cannot be empty."
    app = _resolve_browser(browser, active_app)
    ok, msg = safety.check_allowed(f"browser_switch_tab({q!r}, browser={app!r})")
    if not ok:
        return msg

    eq = _escape_as(q.lower())
    if app == "Safari":
        script = (
            'tell application "Safari"\n'
            "  activate\n"
            "  repeat with w in windows\n"
            "    repeat with t in tabs of w\n"
            f'      set hay to ((name of t) & " " & (URL of t))\n'
            f'      ignoring case\n'
            f'        if hay contains "{eq}" then\n'
            "          set current tab of w to t\n"
            "          set index of w to 1\n"
            '          return "Switched Safari to: " & (name of t)\n'
            "        end if\n"
            "      end ignoring\n"
            "    end repeat\n"
            "  end repeat\n"
            f'  return "No Safari tab matched: {eq}"\n'
            "end tell"
        )
    else:
        script = (
            'tell application "Google Chrome"\n'
            "  activate\n"
            "  repeat with w in windows\n"
            "    set idx to 1\n"
            "    repeat with t in tabs of w\n"
            '      set hay to ((title of t) & " " & (URL of t))\n'
            "      ignoring case\n"
            f'        if hay contains "{eq}" then\n'
            "          set active tab index of w to idx\n"
            "          set index of w to 1\n"
            '          return "Switched Chrome to: " & (title of t)\n'
            "        end if\n"
            "      end ignoring\n"
            "      set idx to idx + 1\n"
            "    end repeat\n"
            "  end repeat\n"
            f'  return "No Chrome tab matched: {eq}"\n'
            "end tell"
        )

    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=5)
    if proc.returncode != 0:
        return f"Failed to switch tab in {app}: {proc.stderr.strip()}"
    return proc.stdout.strip()
