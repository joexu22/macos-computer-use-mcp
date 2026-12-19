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
    {"name": "open_url", "description": "Open a URL in the default browser (via `open`). Works even over SSH.",
     "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
    {"name": "run_applescript", "description": "Run an AppleScript snippet via osascript and return its output. Apple Events work over SSH (may need Automation permission for some apps).",
     "inputSchema": {"type": "object", "properties": {"script": {"type": "string"}}, "required": ["script"]}},
    {"name": "open_app", "description": "Launch or focus a macOS application by name (e.g. 'Safari', 'Terminal', 'Finder').",
     "inputSchema": {"type": "object", "properties": {"app_name": {"type": "string"}}, "required": ["app_name"]}},
    {"name": "manage_windows", "description": "Arrange, minimize, or hide macOS windows: minimize_all, hide_others, show_desktop, minimize, maximize, tile_left, tile_right, center, close_window.",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string"}, "app_name": {"type": "string", "default": ""}}, "required": ["action"]}},
    {"name": "mac_exec", "description": "Complete remote/local execution on this MacBook: mode='shell' (zsh), 'python' (python3 -c), 'applescript', 'jxa', 'clipboard_read', or 'clipboard_write'.",
     "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}, "mode": {"type": "string", "default": "shell"}, "cwd": {"type": "string"}, "timeout": {"type": "integer", "default": 30}}, "required": ["command"]}},
    {"name": "read_file", "description": "Read a text file on this MacBook (supports ~ expansion).",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "max_bytes": {"type": "integer", "default": 65536}}, "required": ["path"]}},
    {"name": "write_file", "description": "Create or overwrite a text file on this MacBook (creates parent directories, supports ~ expansion).",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}},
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
    if name == "open_url":
        rc, _, err = run(["/usr/bin/open", str(args["url"])])
        return err_content(err) if rc else text_content(f"opened {args['url']}")
    if name == "run_applescript":
        rc, out, err = run(["osascript", "-e", str(args["script"])], timeout=30)
        return err_content(err) if rc else text_content(out.decode("utf-8", "replace").strip() or "ok")
    if name == "open_app":
        app_name = str(args["app_name"]).strip()
        if not app_name:
            return err_content("app_name cannot be empty")
        rc, _, err = run(["/usr/bin/open", "-a", app_name], timeout=10)
        return err_content(err.decode("utf-8", "replace")) if rc else text_content(f"opened {app_name}")
    if name == "manage_windows":
        act = str(args["action"]).strip().lower().replace("-", "_").replace(" ", "_")
        app_name = str(args.get("app_name") or "").strip()
        esc = app_name.replace("\\", "\\\\").replace('"', '\\"')
        if act in ("minimize_all", "show_desktop", "hide_all"):
            cond = f'whose background only is false and name is not "{esc}"' if app_name else "whose background only is false"
            finder_part = '\ntry\n  tell application "Finder" to set collapsed of every window to true\nend try' if app_name.lower() != "finder" else ""
            script = f'tell application "System Events" to set visible of every process {cond} to false{finder_part}'
        elif act == "hide_others":
            if app_name:
                script = (f'tell application "{esc}" to activate\n'
                          f'tell application "System Events" to set visible of every process whose background only is false and name is not "{esc}" to false')
            else:
                script = ('tell application "System Events"\n'
                          '  set fn to name of first application process whose frontmost is true\n'
                          '  set visible of every process whose background only is false and name is not fn to false\n'
                          'end tell')
        elif act == "minimize":
            proc = f'process "{esc}"' if app_name else "(first application process whose frontmost is true)"
            script = f'tell application "System Events" to tell {proc} to if (count of windows) > 0 then set value of attribute "AXMinimized" of window 1 to true'
        elif act in ("maximize", "tile_left", "tile_right", "center"):
            sw, sh = screen_size()
            sw, sh = (sw or 1440), (sh or 900)
            mh = 28
            if act == "maximize": x, y, w, h = 0, mh, sw, sh - mh
            elif act == "tile_left": x, y, w, h = 0, mh, sw // 2, sh - mh
            elif act == "tile_right": x, y, w, h = sw // 2, mh, sw - sw // 2, sh - mh
            else:
                w, h = int(sw * 0.72), int((sh - mh) * 0.80)
                x, y = (sw - w) // 2, mh + (sh - mh - h) // 2
            proc = f'process "{esc}"' if app_name else "(first application process whose frontmost is true)"
            script = ((f'tell application "{esc}" to activate\n' if app_name else "")
                      + f'tell application "System Events" to tell {proc}\n'
                      + f'  if (count of windows) > 0 then\n    set position of window 1 to {{{x}, {y}}}\n    set size of window 1 to {{{w}, {h}}}\n  end if\nend tell')
        elif act == "close_window":
            proc = f'process "{esc}"' if app_name else "(first application process whose frontmost is true)"
            script = f'tell application "System Events" to tell {proc} to keystroke "w" using command down'
        else:
            return err_content(f"unknown window action: {act}")
        rc, out, err = run(["osascript", "-e", script], timeout=10)
        return err_content(err.decode("utf-8", "replace")) if rc else text_content(out.decode("utf-8", "replace").strip() or f"{act} ok")
    if name == "mac_exec":
        mode = str(args.get("mode") or "shell").strip().lower()
        cmd_str = str(args.get("command") or "")
        cwd = os.path.expanduser(str(args["cwd"])) if args.get("cwd") else None
        timeout = max(1, min(60, int(args.get("timeout", 30))))
        if mode == "clipboard_read":
            rc, out, err = run(["/usr/bin/pbpaste"], timeout=5)
            return err_content(err.decode("utf-8", "replace")) if rc else text_content(out.decode("utf-8", "replace")[:8000])
        if mode == "clipboard_write":
            p = subprocess.run(["/usr/bin/pbcopy"], input=cmd_str.encode("utf-8"), capture_output=True, timeout=5)
            return err_content(p.stderr.decode("utf-8", "replace")) if p.returncode else text_content(f"copied {len(cmd_str)} chars")
        if mode == "applescript":
            argv = ["osascript", "-e", cmd_str]
        elif mode == "jxa":
            argv = ["osascript", "-l", "JavaScript", "-e", cmd_str]
        elif mode == "python":
            argv = ["/usr/bin/python3", "-c", cmd_str]
        elif mode == "shell":
            argv = ["/bin/zsh", "-lc", cmd_str]
        else:
            return err_content(f"unknown mode: {mode}")
        try:
            p = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return err_content(f"timeout after {timeout}s")
        out = p.stdout.decode("utf-8", "replace").strip()
        err = p.stderr.decode("utf-8", "replace").strip()
        combined = f"{out}\n[stderr] {err}".strip() if (out and err) else (out or err or "(no output)")
        body = f"Exit {p.returncode}:\n{combined[:8000]}"
        return err_content(body) if p.returncode else text_content(body)
    if name == "read_file":
        path = os.path.expanduser(str(args["path"]))
        max_b = max(1, min(1048576, int(args.get("max_bytes", 65536))))
        with open(path, "rb") as f:
            data = f.read(max_b)
        return text_content(data.decode("utf-8", "replace"))
    if name == "write_file":
        path = os.path.expanduser(str(args["path"]))
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(args["content"]))
        return text_content(f"wrote {len(str(args['content']))} chars to {path}")
    return err_content(f"unknown tool {name}")

def text_content(s):
    return {"content": [{"type": "text", "text": str(s)}]}

def err_content(s):
    return {"content": [{"type": "text", "text": str(s)}], "isError": True}

# ---- shared JSON-RPC dispatch ----------------------------------------------

def dispatch(msg):
    """Handle one JSON-RPC message. Returns a response dict, or None for notifications."""
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": msg.get("params", {}).get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "macos-computer-use", "version": "1.1.0"}}}
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params", {})
        try:
            result = call_tool(params.get("name"), params.get("arguments", {}) or {})
        except Exception as e:
            result = err_content(f"exception: {e}")
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return None

# ---- stdio transport -------------------------------------------------------

def run_stdio():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = dispatch(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()

# ---- HTTP transport (MCP Streamable HTTP, JSON responses) ------------------

def run_http(host, port, token):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _auth_ok(self):
            if not token:
                return True
            return self.headers.get("Authorization", "") == f"Bearer {token}"

        def _send_json(self, obj, code=200, extra=None):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not self._auth_ok():
                self._send_json({"error": "unauthorized"}, 401); return
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length else b""
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                self._send_json({"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32700, "message": "parse error"}}, 400)
                return
            if isinstance(msg, list):
                out = [r for r in (dispatch(m) for m in msg) if r is not None]
                if not out:
                    self.send_response(202); self.send_header("Content-Length", "0"); self.end_headers()
                else:
                    self._send_json(out, extra={"Mcp-Session-Id": "macos-cu"})
                return
            resp = dispatch(msg)
            if resp is None:
                self.send_response(202); self.send_header("Content-Length", "0"); self.end_headers()
            else:
                self._send_json(resp, extra={"Mcp-Session-Id": "macos-cu"})

        def do_GET(self):
            # No server-initiated streaming; MCP clients tolerate 405 here.
            self.send_response(405); self.send_header("Content-Length", "0"); self.end_headers()

        def do_DELETE(self):
            self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer((host, port), Handler)
    sys.stderr.write(f"macos-computer-use MCP (HTTP) listening on http://{host}:{port}/mcp\n")
    sys.stderr.flush()
    srv.serve_forever()

# ---- entrypoint ------------------------------------------------------------

def main():
    args = sys.argv[1:]
    if args and args[0] == "--http":
        # --http [HOST:]PORT   (default host 127.0.0.1)
        spec = args[1] if len(args) > 1 else "127.0.0.1:8765"
        host, _, port = spec.rpartition(":")
        host = host or "127.0.0.1"
        run_http(host, int(port), os.environ.get("MCP_TOKEN", ""))
    else:
        run_stdio()

if __name__ == "__main__":
    main()
