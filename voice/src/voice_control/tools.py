"""Gemini Live API tool declarations and action dispatcher."""

from __future__ import annotations

from typing import Any

from google.genai import types

from .a11y import format_frontmost_ui
from .actions import MacController
from .browser import browser_list_tabs, browser_navigate, browser_switch_tab


def build_computer_use_tools(*, include_planner: bool = False) -> types.Tool:
    """Return Gemini function declarations for macOS computer control."""
    decls: list[types.FunctionDeclaration] = []
    if include_planner:
        decls.append(
            types.FunctionDeclaration(
                name="execute_task",
                description=(
                    "Delegate any multi-step, visual clicking, UI navigation, form-filling, or complex "
                    "desktop/terminal task to Brain 2 (experimental verified executor with "
                    "Accessibility UI tree + before/after visual verification)."
                ),
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "goal": types.Schema(
                            type=types.Type.STRING,
                            description="Clear, specific description of the exact outcome to achieve on screen",
                        ),
                    },
                    required=["goal"],
                ),
            )
        )
    decls.extend([
        types.FunctionDeclaration(
            name="click_element",
            description=(
                "Click a numbered yellow Set-of-Mark badge [1..40] shown on the latest screenshot. "
                "ALWAYS prefer this over raw click(x, y) when the target has a numbered badge — "
                "it hits the exact Accessibility element center with 0% pixel-guessing error."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "element_id": types.Schema(type=types.Type.INTEGER, description="Badge number shown on screen (e.g. 14)"),
                    "button": types.Schema(type=types.Type.STRING, description="'left' or 'right' (default 'left')"),
                    "clicks": types.Schema(type=types.Type.INTEGER, description="1 for single, 2 for double (default 1)"),
                },
                required=["element_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="type_into_element",
            description=(
                "Click a numbered Set-of-Mark input/search field [1..40] by ID to focus it, "
                "then type text and optionally press Return."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "element_id": types.Schema(type=types.Type.INTEGER, description="Badge number of the input field"),
                    "text": types.Schema(type=types.Type.STRING, description="Exact text to type"),
                    "press_enter": types.Schema(type=types.Type.BOOLEAN, description="Press Return after typing (default true)"),
                },
                required=["element_id", "text"],
            ),
        ),
        types.FunctionDeclaration(
            name="browser_navigate",
            description=(
                "Navigate the active tab (or open a new tab) directly in Safari or Google Chrome "
                "and bring the browser to the front — no need to click the address bar."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "url": types.Schema(type=types.Type.STRING, description="http:// or https:// URL"),
                    "browser": types.Schema(type=types.Type.STRING, description="'Safari' or 'Google Chrome' (optional)"),
                    "new_tab": types.Schema(type=types.Type.BOOLEAN, description="Open in a new tab instead of current tab (default false)"),
                },
                required=["url"],
            ),
        ),
        types.FunctionDeclaration(
            name="browser_list_tabs",
            description="List open tab titles and URLs in Google Chrome or Safari.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "browser": types.Schema(type=types.Type.STRING, description="'Safari' or 'Google Chrome' (optional)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="browser_switch_tab",
            description="Switch directly to an open tab in Google Chrome or Safari matching a title/URL keyword.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(type=types.Type.STRING, description="Keyword matching tab title or URL (e.g. 'github', 'hacker news')"),
                    "browser": types.Schema(type=types.Type.STRING, description="'Safari' or 'Google Chrome' (optional)"),
                },
                required=["query"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_ui_elements",
            description=(
                "Inspect the frontmost macOS window's Accessibility UI tree to get exact normalized "
                "(x, y) coordinates of clickable buttons, links, and text fields."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(
                        type=types.Type.STRING,
                        description="Optional substring filter (e.g. 'Submit', 'Search')",
                    ),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="click",
            description=(
                "Click on the macOS screen using normalized coordinates (0..1000). "
                "(0,0) is top-left and (1000,1000) is bottom-right."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "x": types.Schema(type=types.Type.NUMBER, description="Normalized X coordinate (0..1000)"),
                    "y": types.Schema(type=types.Type.NUMBER, description="Normalized Y coordinate (0..1000)"),
                    "button": types.Schema(
                        type=types.Type.STRING,
                        description="Mouse button: 'left' or 'right' (default 'left')",
                    ),
                    "clicks": types.Schema(
                        type=types.Type.INTEGER,
                        description="Number of clicks: 1 for single, 2 for double, 3 for triple",
                    ),
                },
                required=["x", "y"],
            ),
        ),
        types.FunctionDeclaration(
            name="move_mouse",
            description="Move the mouse cursor to normalized coordinates (0..1000) without clicking.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "x": types.Schema(type=types.Type.NUMBER, description="Normalized X coordinate (0..1000)"),
                    "y": types.Schema(type=types.Type.NUMBER, description="Normalized Y coordinate (0..1000)"),
                },
                required=["x", "y"],
            ),
        ),
        types.FunctionDeclaration(
            name="drag",
            description="Click and drag from (x1, y1) to (x2, y2) in normalized 0..1000 coordinates.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "x1": types.Schema(type=types.Type.NUMBER, description="Start X (0..1000)"),
                    "y1": types.Schema(type=types.Type.NUMBER, description="Start Y (0..1000)"),
                    "x2": types.Schema(type=types.Type.NUMBER, description="End X (0..1000)"),
                    "y2": types.Schema(type=types.Type.NUMBER, description="End Y (0..1000)"),
                },
                required=["x1", "y1", "x2", "y2"],
            ),
        ),
        types.FunctionDeclaration(
            name="scroll",
            description="Scroll vertically (dy) or horizontally (dx). Positive dy scrolls up, negative dy scrolls down.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "dy": types.Schema(type=types.Type.INTEGER, description="Vertical scroll lines (negative = down, positive = up)"),
                    "dx": types.Schema(type=types.Type.INTEGER, description="Horizontal scroll lines (default 0)"),
                    "x": types.Schema(type=types.Type.NUMBER, description="Optional normalized X to hover before scrolling"),
                    "y": types.Schema(type=types.Type.NUMBER, description="Optional normalized Y to hover before scrolling"),
                },
                required=["dy"],
            ),
        ),
        types.FunctionDeclaration(
            name="type_text",
            description="Type Unicode text at the current cursor focus without pressing Return.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "text": types.Schema(type=types.Type.STRING, description="Exact text to type"),
                },
                required=["text"],
            ),
        ),
        types.FunctionDeclaration(
            name="type_and_submit",
            description=(
                "Type a command, prompt, or message directly into the currently focused terminal, "
                "chat box, or app and press Return to execute/submit it."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "text": types.Schema(
                        type=types.Type.STRING,
                        description="Exact command, prompt, or message to type into the focused window",
                    ),
                    "press_enter": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="Whether to press Return after typing (default true)",
                    ),
                },
                required=["text"],
            ),
        ),
        types.FunctionDeclaration(
            name="manage_windows",
            description=(
                "Instantly arrange, minimize, or hide macOS windows in one call: "
                "'minimize_all' (hide all windows, or all except app_name), 'hide_others', "
                "'show_desktop', 'minimize', 'maximize', 'tile_left', 'tile_right', 'center', or 'close_window'."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "action": types.Schema(
                        type=types.Type.STRING,
                        description="Action: minimize_all, hide_others, show_desktop, minimize, maximize, tile_left, tile_right, center, or close_window",
                    ),
                    "app_name": types.Schema(
                        type=types.Type.STRING,
                        description="Optional app name to target (or keep visible for minimize_all/hide_others)",
                    ),
                },
                required=["action"],
            ),
        ),
        types.FunctionDeclaration(
            name="run_applescript",
            description=(
                "Run any macOS AppleScript or JXA (JavaScript for Automation) snippet via osascript "
                "to control apps, System Events, Finder, Safari, Music, volume, dark mode, or windows."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "script": types.Schema(type=types.Type.STRING, description="AppleScript or JXA source code"),
                    "language": types.Schema(
                        type=types.Type.STRING,
                        description="'AppleScript' (default) or 'JavaScript' (JXA)",
                    ),
                },
                required=["script"],
            ),
        ),
        types.FunctionDeclaration(
            name="mac_exec",
            description=(
                "Full local MacBook execution tool — run anything on this Mac: zsh shell commands (mode='shell'), "
                "Python 3 scripts (mode='python'), AppleScript (mode='applescript'), JXA (mode='jxa'), "
                "or read/write the clipboard (mode='clipboard_read' / 'clipboard_write')."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "command": types.Schema(
                        type=types.Type.STRING,
                        description="Shell command, Python script, AppleScript/JXA snippet, or clipboard text (empty ok for clipboard_read)",
                    ),
                    "mode": types.Schema(
                        type=types.Type.STRING,
                        description="'shell' (default), 'python', 'applescript', 'jxa', 'clipboard_read', or 'clipboard_write'",
                    ),
                    "cwd": types.Schema(type=types.Type.STRING, description="Optional working directory"),
                    "timeout": types.Schema(type=types.Type.INTEGER, description="Timeout in seconds (1..60, default 30)"),
                },
                required=["command"],
            ),
        ),
        types.FunctionDeclaration(
            name="run_shell_command",
            description=(
                "Execute a macOS zsh command directly in the background and return its stdout/stderr "
                "so you can read or summarize the result for the user."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "command": types.Schema(
                        type=types.Type.STRING,
                        description="Shell command to execute (e.g. 'git status', 'ls -la', 'pwd')",
                    ),
                    "cwd": types.Schema(
                        type=types.Type.STRING,
                        description="Optional working directory path",
                    ),
                },
                required=["command"],
            ),
        ),
        types.FunctionDeclaration(
            name="run_in_terminal",
            description=(
                "Run a shell command visibly in a real interactive macOS Terminal window so the user "
                "can see it run and interact with it."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "command": types.Schema(
                        type=types.Type.STRING,
                        description="Shell command to execute visibly in Terminal.app",
                    ),
                },
                required=["command"],
            ),
        ),
        types.FunctionDeclaration(
            name="press_key",
            description=(
                "Press a key or keyboard shortcut (e.g., key='c', modifiers=['cmd'] for Copy, "
                "or key='space', modifiers=['cmd'] for Spotlight, or key='return')."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "key": types.Schema(
                        type=types.Type.STRING,
                        description="Key name: a-z, 0-9, return, tab, space, escape, backspace, up, down, left, right, f1-f12",
                    ),
                    "modifiers": types.Schema(
                        type=types.Type.ARRAY,
                        items=types.Schema(type=types.Type.STRING),
                        description="Optional modifiers: cmd, shift, alt/option, ctrl",
                    ),
                },
                required=["key"],
            ),
        ),
        types.FunctionDeclaration(
            name="open_app",
            description="Launch or focus a macOS application by name (e.g., 'Safari', 'Antigravity', 'Notes', 'Terminal').",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "app_name": types.Schema(type=types.Type.STRING, description="macOS application name"),
                },
                required=["app_name"],
            ),
        ),
        types.FunctionDeclaration(
            name="open_url",
            description=(
                "Open an http:// or https:// URL in the default browser or a specific browser app "
                "(e.g. app='Safari' or app='Google Chrome') and bring it to the front."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "url": types.Schema(type=types.Type.STRING, description="HTTP/HTTPS URL to open"),
                    "app": types.Schema(
                        type=types.Type.STRING,
                        description="Optional specific browser app name (e.g. 'Safari', 'Google Chrome')",
                    ),
                },
                required=["url"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_active_app",
            description="Return the name of the currently focused macOS application.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="list_windows",
            description=(
                "List currently visible on-screen macOS windows with app name, title, "
                "and normalized 0..1000 bounding boxes."
            ),
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="highlight",
            description=(
                "Draw a glowing click-through target ring and optional label over a screen coordinate "
                "(0..1000) to visually point something out to the user (Skydive/Clicky style)."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "x": types.Schema(type=types.Type.NUMBER, description="Normalized X (0..1000)"),
                    "y": types.Schema(type=types.Type.NUMBER, description="Normalized Y (0..1000)"),
                    "label": types.Schema(type=types.Type.STRING, description="Short callout label"),
                    "duration": types.Schema(type=types.Type.NUMBER, description="Seconds to display (default 2.5)"),
                },
                required=["x", "y"],
            ),
        ),
        types.FunctionDeclaration(
            name="wait",
            description="Pause briefly (0.1 to 5.0 seconds) while an app or page finishes loading.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "seconds": types.Schema(type=types.Type.NUMBER, description="Seconds to wait (max 5.0)"),
                },
                required=["seconds"],
            ),
        ),
    ])
    return types.Tool(function_declarations=decls)


def _schema_to_json_schema(schema: types.Schema | None) -> dict[str, Any]:
    """Convert a google.genai.types.Schema into a JSON Schema dict for Live Interactions API."""
    if schema is None:
        return {"type": "object", "properties": {}}
    type_val = getattr(schema, "type", None)
    type_name = type_val.value.lower() if hasattr(type_val, "value") else str(type_val or "object").lower()
    out: dict[str, Any] = {"type": type_name}
    if getattr(schema, "description", None):
        out["description"] = schema.description
    if getattr(schema, "properties", None) is not None:
        out["properties"] = {
            k: _schema_to_json_schema(v) for k, v in schema.properties.items()
        }
    elif type_name == "object":
        out["properties"] = {}
    if getattr(schema, "required", None):
        out["required"] = list(schema.required)
    if getattr(schema, "items", None) is not None:
        out["items"] = _schema_to_json_schema(schema.items)
    if getattr(schema, "enum", None):
        out["enum"] = list(schema.enum)
    return out


def build_interactions_tools(*, include_planner: bool = False) -> list[dict[str, Any]]:
    """Return Live Interactions API tool declarations (JSON Schema) for macOS computer control."""
    tool = build_computer_use_tools(include_planner=include_planner)
    result: list[dict[str, Any]] = []
    for decl in tool.function_declarations or []:
        result.append(
            {
                "type": "function",
                "name": decl.name,
                "description": decl.description or "",
                "parameters": _schema_to_json_schema(decl.parameters),
            }
        )
    return result


def build_openai_tools(*, include_planner: bool = False) -> list[dict[str, Any]]:
    """Return OpenAI / DeepSeek compatible tool declarations for macOS computer control."""
    tool = build_computer_use_tools(include_planner=include_planner)
    result: list[dict[str, Any]] = []
    for decl in tool.function_declarations or []:
        result.append(
            {
                "type": "function",
                "function": {
                    "name": decl.name,
                    "description": decl.description or "",
                    "parameters": _schema_to_json_schema(decl.parameters),
                },
            }
        )
    return result


def dispatch_tool_call(
    controller: MacController,
    name: str,
    args: dict[str, Any] | None,
    *,
    planner: Any | None = None,
    epoch: int | None = None,
    observation_id: int | None = None,
) -> dict[str, Any]:
    """Execute a declared tool call on the MacController (or Brain 2 planner) and return a JSON-serializable dict."""
    a = args or {}
    ctx = (
        controller.execution_context(epoch=epoch, observation_id=observation_id)
        if hasattr(controller, "execution_context")
        else None
    )
    try:
        if ctx is not None:
            ctx.__enter__()
        if name == "execute_task":
            if planner is None:
                res = "Brain 2 planner is not configured."
            else:
                res = planner.execute_task(goal=str(a["goal"]))
        elif name == "get_ui_elements":
            res = format_frontmost_ui(query=str(a.get("query", "")))
        elif name == "click_element":
            res = controller.click_element(
                element_id=int(a["element_id"]),
                button=str(a.get("button", "left")),
                clicks=int(a.get("clicks", 1)),
            )
        elif name == "type_into_element":
            res = controller.type_into_element(
                element_id=int(a["element_id"]),
                text=str(a["text"]),
                press_enter=bool(a.get("press_enter", True)),
            )
        elif name == "browser_navigate":
            res = browser_navigate(
                controller.safety,
                url=str(a["url"]),
                browser=str(a["browser"]) if a.get("browser") else None,
                new_tab=bool(a.get("new_tab", False)),
                active_app=controller.get_active_app(),
            )
        elif name == "browser_list_tabs":
            res = browser_list_tabs(
                browser=str(a["browser"]) if a.get("browser") else None,
                active_app=controller.get_active_app(),
            )
        elif name == "browser_switch_tab":
            res = browser_switch_tab(
                controller.safety,
                query=str(a["query"]),
                browser=str(a["browser"]) if a.get("browser") else None,
                active_app=controller.get_active_app(),
            )
        elif name == "click":
            res = controller.click(
                x=float(a["x"]),
                y=float(a["y"]),
                button=str(a.get("button", "left")),
                clicks=int(a.get("clicks", 1)),
            )
        elif name == "move_mouse":
            res = controller.move_mouse(x=float(a["x"]), y=float(a["y"]))
        elif name == "drag":
            res = controller.drag(
                x1=float(a["x1"]),
                y1=float(a["y1"]),
                x2=float(a["x2"]),
                y2=float(a["y2"]),
            )
        elif name == "scroll":
            res = controller.scroll(
                dy=int(a["dy"]),
                dx=int(a.get("dx", 0)),
                x=float(a["x"]) if a.get("x") is not None else None,
                y=float(a["y"]) if a.get("y") is not None else None,
            )
        elif name == "type_text":
            res = controller.type_text(text=str(a["text"]))
        elif name == "type_and_submit":
            res = controller.type_and_submit(
                text=str(a["text"]),
                press_enter=bool(a.get("press_enter", True)),
            )
        elif name == "manage_windows":
            res = controller.manage_windows(
                action=str(a["action"]),
                app_name=str(a.get("app_name", "")),
            )
        elif name == "run_applescript":
            res = controller.run_applescript(
                script=str(a["script"]),
                language=str(a.get("language", "AppleScript")),
            )
        elif name == "mac_exec":
            res = controller.mac_exec(
                command=str(a.get("command", "")),
                mode=str(a.get("mode", "shell")),
                cwd=str(a["cwd"]) if a.get("cwd") else None,
                timeout=int(a.get("timeout", 30)),
            )
        elif name == "run_shell_command":
            res = controller.run_shell_command(
                command=str(a["command"]),
                cwd=str(a["cwd"]) if a.get("cwd") else None,
            )
        elif name == "run_in_terminal":
            res = controller.run_in_terminal(command=str(a["command"]))
        elif name == "press_key":
            mods = a.get("modifiers") or []
            res = controller.press_key(key=str(a["key"]), modifiers=[str(m) for m in mods])
        elif name == "open_app":
            res = controller.open_app(app_name=str(a["app_name"]))
        elif name == "open_url":
            res = controller.open_url(
                url=str(a["url"]),
                app=str(a["app"]) if a.get("app") else None,
            )
        elif name == "get_active_app":
            res = controller.get_active_app()
        elif name == "list_windows":
            res = controller.list_windows()
        elif name == "highlight":
            res = controller.highlight(
                x=float(a["x"]),
                y=float(a["y"]),
                label=str(a.get("label", "")),
                duration=float(a.get("duration", 2.5)),
            )
        elif name == "wait":
            res = controller.wait(seconds=float(a["seconds"]))
        else:
            res = f"Unknown tool: {name}"
        return {"result": res}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    finally:
        if ctx is not None:
            ctx.__exit__(None, None, None)
