# macOS Computer-Use MCP Server

A tiny [Model Context Protocol](https://modelcontextprotocol.io) server that gives
an MCP client (e.g. Claude Code) **screen-capture, mouse, and keyboard control of a
macOS desktop** — using only system tools. No Homebrew, no pip packages, no
downloaded binaries.

- `server.py` — stdio MCP server, pure Python 3 (standard library only)
- `mac_input.c` — a ~90-line CoreGraphics helper for mouse events, built with the
  system `clang`

It shells out to:
- `screencapture` for screenshots (needs **Screen Recording** permission)
- a compiled `mac_input` for mouse move/click/drag/scroll (needs **Accessibility**)
- `osascript` for keyboard input (needs **Accessibility**)

## Tools

`screenshot`, `cursor_position`, `left_click`, `right_click`, `double_click`,
`mouse_move`, `left_click_drag`, `scroll`, `type`, `key`.

## Build

```sh
clang -O2 -framework ApplicationServices -o mac_input mac_input.c
```

## Register with Claude Code

```sh
claude mcp add desktop --scope user -- /usr/bin/python3 /absolute/path/to/server.py
```

(Any MCP client works; point it at `python3 server.py` over stdio.)

## macOS permissions

Grant the app that launches the server both permissions in
**System Settings → Privacy & Security**:

- **Accessibility** — for mouse/keyboard. Add the launching app (Terminal/iTerm)
  and the compiled `mac_input` binary.
- **Screen Recording** — for `screenshot`. Add the same launching app.

Without these, `screenshot` returns only the wallpaper (no windows) and mouse/keyboard
events are silently ignored.

## Note on SSH / remote use

macOS ties Screen Recording and Accessibility to the process that launched the work.
Commands arriving over a **plain SSH session** are attributed to the SSH daemon, which
macOS will not grant these permissions to — so raw screen capture and input injection
**do not work from a bare SSH shell**. Run the server from a process inside the Mac's
GUI login session (e.g. a Terminal you've granted permissions to; a `tmux` started from
that Terminal and attached over SSH keeps the GUI session's context).

App-level automation via Apple Events (e.g. AppleScript telling a browser to open a URL)
*does* work over SSH and is often a better fit for web tasks.

## Quick self-test (no MCP client needed)

```sh
./mac_input pos                          # prints live cursor x y (no permission needed)
./mac_input move 400 400                 # needs Accessibility
screencapture -x /tmp/t.png && echo ok   # needs Screen Recording
```

## Security

This server grants an MCP client full control of the desktop it runs on and the ability
to capture the screen. Only connect trusted clients, and be deliberate about which
machine you run it on.

## License

MIT — see [LICENSE](LICENSE).
