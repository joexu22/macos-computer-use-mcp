#!/usr/bin/env python3
"""
macOS desktop computer-use MCP server (stdio, newline-delimited JSON-RPC 2.0).

No third-party dependencies. Uses:
  - screencapture  (screenshots)   -> needs Screen Recording permission
  - ./mac_input    (mouse, CGEvent)-> needs Accessibility permission
  - osascript      (keyboard)      -> needs Accessibility permission

Register with:
  claude mcp add computer-use -- /usr/bin/python3 <this dir>/server.py
"""
import sys, os, json, base64, subprocess, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
MAC_INPUT = os.path.join(HERE, "mac_input")

# ---- helpers ---------------------------------------------------------------

def run(cmd, timeout=15):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, b"", b"timeout"

def screen_size():
    # Parse main display resolution from system_profiler (points ~ screencapture coords).
    rc, out, _ = run(["osascript", "-e",
        'tell application "Finder" to get bounds of window of desktop'])
    if rc == 0 and out.strip():
        try:
            b = [int(x.strip()) for x in out.decode().strip().split(",")]
            return b[2], b[3]
        except Exception:
            pass
    return None, None

def take_screenshot():
    fd, path = tempfile.mkstemp(suffix=".png", prefix="cu_")
    os.close(fd)
    rc, _, err = run(["/usr/sbin/screencapture", "-x", "-C", path])
    if rc != 0:
        return None, err.decode("utf-8", "replace")
    try:
        with open(path, "rb") as f:
            data = f.read()
    finally:
        try: os.remove(path)
        except OSError: pass
    return data, None

# AppleScript key-code map for non-text keys.
KEYCODES = {
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51,
    "backspace": 51, "escape": 53, "esc": 53, "forwarddelete": 117,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
}
MODMAP = {"cmd": "command", "command": "command", "meta": "command",
          "ctrl": "control", "control": "control",
          "alt": "option", "option": "option", "opt": "option",
          "shift": "shift"}

def press_key(spec):
    parts = [p.strip() for p in spec.replace(" ", "").split("+") if p.strip()]
    if not parts:
        return "empty key"
    mods = [MODMAP[p.lower()] for p in parts[:-1] if p.lower() in MODMAP]
    key = parts[-1]
    using = ""
    if mods:
        using = " using {" + ", ".join(m + " down" for m in mods) + "}"
    kl = key.lower()
    if kl in KEYCODES:
        script = f'tell application "System Events" to key code {KEYCODES[kl]}{using}'
        rc, _, err = run(["osascript", "-e", script])
    else:
        # single character / literal, passed as argv so no escaping issues
        script = ('on run argv\n'
                  f'tell application "System Events" to keystroke (item 1 of argv){using}\n'
                  'end run')
        rc, _, err = run(["osascript", "-e", script, "--", key])
    return None if rc == 0 else err.decode("utf-8", "replace")

def type_text(text):
    script = ('on run argv\n'
              'tell application "System Events" to keystroke (item 1 of argv)\n'
              'end run')
    rc, _, err = run(["osascript", "-e", script, "--", text], timeout=30)
    return None if rc == 0 else err.decode("utf-8", "replace")

def mouse(*args):
    rc, out, err = run([MAC_INPUT, *[str(a) for a in args]])
    return rc, out.decode("utf-8", "replace").strip(), err.decode("utf-8", "replace")

# ---- tool definitions ------------------------------------------------------

TOOLS = [
    {"name": "screenshot", "description": "Capture the M2 desktop and return it as a PNG image.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "cursor_position", "description": "Get the current mouse cursor (x, y).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "left_click", "description": "Left-click at screen coordinates (x, y).",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}}, "required": ["x", "y"]}},
    {"name": "right_click", "description": "Right-click at (x, y).",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}}, "required": ["x", "y"]}},
    {"name": "double_click", "description": "Double-click at (x, y).",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}}, "required": ["x", "y"]}},
    {"name": "mouse_move", "description": "Move the cursor to (x, y).",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}}, "required": ["x", "y"]}},
    {"name": "left_click_drag", "description": "Drag from (x1,y1) to (x2,y2).",
     "inputSchema": {"type": "object", "properties": {"x1": {"type": "number"}, "y1": {"type": "number"}, "x2": {"type": "number"}, "y2": {"type": "number"}}, "required": ["x1", "y1", "x2", "y2"]}},
    {"name": "scroll", "description": "Scroll at (x,y) by dx,dy lines (positive dy = up).",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "dx": {"type": "number", "default": 0}, "dy": {"type": "number", "default": -3}}, "required": ["x", "y"]}},
    {"name": "type", "description": "Type a string of text at the current focus.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "key", "description": "Press a key or chord, e.g. 'Return', 'cmd+a', 'ctrl+c', 'Escape'.",
     "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]}},
]

def call_tool(name, args):
    if name == "screenshot":
        data, err = take_screenshot()
        if data is None:
            return err_content(f"screenshot failed: {err} (grant Screen Recording permission)")
        b64 = base64.b64encode(data).decode()
        return {"content": [{"type": "image", "data": b64, "mimeType": "image/png"}]}
    if name == "cursor_position":
        rc, out, err = mouse("pos")
        return err_content(err) if rc else text_content(out)
    if name in ("left_click", "right_click", "double_click", "mouse_move"):
        x, y = args["x"], args["y"]
        if name == "left_click":   rc, _, err = mouse("click", x, y, "left")
        elif name == "right_click": rc, _, err = mouse("click", x, y, "right")
        elif name == "double_click": rc, _, err = mouse("double", x, y)
        else:                       rc, _, err = mouse("move", x, y)
        return err_content(f"{err} (grant Accessibility permission)") if rc else text_content(f"{name} at ({x},{y}) ok")
    if name == "left_click_drag":
        rc, _, err = mouse("drag", args["x1"], args["y1"], args["x2"], args["y2"])
        return err_content(err) if rc else text_content("drag ok")
    if name == "scroll":
        rc, _, err = mouse("scroll", args["x"], args["y"], int(args.get("dx", 0)), int(args.get("dy", -3)))
        return err_content(err) if rc else text_content("scroll ok")
    if name == "type":
        err = type_text(args["text"])
        return err_content(f"{err} (grant Accessibility permission)") if err else text_content("typed")
    if name == "key":
        err = press_key(args["key"])
        return err_content(f"{err} (grant Accessibility permission)") if err else text_content(f"pressed {args['key']}")
    return err_content(f"unknown tool {name}")

def text_content(s):
    return {"content": [{"type": "text", "text": str(s)}]}

def err_content(s):
    return {"content": [{"type": "text", "text": str(s)}], "isError": True}

# ---- JSON-RPC stdio loop ---------------------------------------------------

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        mid = msg.get("id")
        method = msg.get("method")
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": msg.get("params", {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "macos-computer-use", "version": "1.0.0"}}})
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = msg.get("params", {})
            try:
                result = call_tool(params.get("name"), params.get("arguments", {}) or {})
            except Exception as e:
                result = err_content(f"exception: {e}")
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            if mid is not None:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}})

if __name__ == "__main__":
    main()
