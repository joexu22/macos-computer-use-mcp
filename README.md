# macOS Computer-Use MCP — Cheap Skydive for macOS

**Goal: bring OpenAI Skydive–style voice + live-screen desktop control to macOS for pennies, without a $100–$500/mo subscription.**

OpenAI's Skydive proved how natural a Mac feels when you can just talk to your screen, watch actions happen in real time, and interrupt instantly. This repo is a hackable, pay-as-you-go DIY alternative built from two clean pieces:

1. **Voice-first live desktop & terminal control (`voice/`)** — streams push-to-talk audio (`Control + Option + Command`) + live screenshots to **Gemini Live API** (`gemini-4-live`), executes native macOS Quartz mouse/keyboard/app/shell actions, and stops instantly on double-`Esc`. Costs pennies per session on standard API billing.
2. **Zero-dependency macOS Computer-Use MCP Server (`server.py` + `mac_input.c`)** — gives any MCP client (e.g. Claude Code) screen-capture, mouse, and keyboard control of a local or **remote** Mac over SSH/HTTP using only macOS system tools. No Homebrew, no pip packages, no downloaded binaries required for the core server.

> See [`research/`](research/README.md) for reference repos pulled in as submodules (including Farza's open-source Clicky cursor-buddy/overlay UI in `research/ai-waifu/`) as we build toward full Skydive parity (overlays, ScreenCaptureKit, and remote voice control).

---

## Core MCP Server (`server.py` + `mac_input.c`)

- `server.py` — stdio & HTTP MCP server, pure Python 3 (standard library only)
- `mac_input.c` — a ~90-line CoreGraphics helper for mouse events, built with the
  system `clang`

It shells out to:
- `screencapture` for screenshots (needs **Screen Recording** permission)
- a compiled `mac_input` for mouse move/click/drag/scroll (needs **Accessibility**)
- `osascript` for keyboard input (needs **Accessibility**)

## Tools

`screenshot`, `cursor_position`, `left_click`, `right_click`, `double_click`,
`mouse_move`, `left_click_drag`, `scroll`, `type`, `key`, `open_url`,
`run_applescript`.

`open_url` and `run_applescript` use the `open` command / Apple Events and work
**even over SSH**; the rest need the on-screen permissions below.

## Build

```sh
clang -O2 -framework ApplicationServices -o mac_input mac_input.c
```

## Run

Two transports, same tools:

```sh
python3 server.py                     # stdio (default) — for a local MCP client
python3 server.py --http 127.0.0.1:8765   # HTTP (MCP Streamable HTTP) — for remote use
```

Optional bearer auth for the HTTP mode: set `MCP_TOKEN=<secret>` in the
environment and have the client send `Authorization: Bearer <secret>`.

## Register with an MCP client (Claude Code)

Local, stdio:

```sh
claude mcp add desktop --scope user -- /usr/bin/python3 /absolute/path/to/server.py
```

Remote, over HTTP (see "Remote use" below):

```sh
claude mcp add --transport http desktop-remote http://127.0.0.1:8765/mcp
```

## Remote use (control another Mac's desktop over the network)

Run the HTTP server on the **target** Mac bound to loopback, and reach it from
your client machine through an **SSH tunnel** — no port is ever exposed to the
network:

1. On the target Mac (ideally via the LaunchAgent below so it runs in the GUI
   login session): `python3 server.py --http 127.0.0.1:8765`
2. On the client machine: `ssh -f -N -L 8765:127.0.0.1:8765 <target-host>`
3. Register it: `claude mcp add --transport http desktop-remote http://127.0.0.1:8765/mcp`

Your MCP client can now drive the target Mac's desktop. `open_url` /
`run_applescript` work immediately; `screenshot` / mouse / keyboard work once the
server runs in the GUI session with the permissions below.

### Run it in the GUI session (LaunchAgent)

`launchd/com.example.macos-computer-use.plist` is a template. Edit the paths, then:

```sh
cp launchd/com.example.macos-computer-use.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.macos-computer-use.plist
```

Running it as a GUI-session LaunchAgent (rather than over a bare SSH shell) is
what lets `screenshot` and input injection actually work, because macOS attributes
the events to the logged-in session. You still grant the permissions below once.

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

## Voice-Activated Mode (Optional)

Want to drive this Mac hands-free with your voice (like OpenAI's Skydive)? See [`voice/`](voice/README.md) — an optional Gemini Live API voice + live-screen + computer-use companion that keeps the core MCP server zero-dependency while adding:

- **Push-to-talk (`Control + Option + Command`)**: stream voice + live screenshots to `gemini-4-live` and hear spoken responses back
- **Direct desktop & terminal control**: mouse/keyboard actions, `type_and_submit` into any focused app/CLI, `run_shell_command`, and `run_in_terminal`
- **Built-in safety**: double-tap `Esc` instant kill switch, `--dry-run` mode, and confirmation prompts for destructive shortcuts/commands

```sh
cd voice
cp .env.example .env   # add GEMINI_API_KEY
uv sync
uv run voice-control --check-permissions
uv run voice-control
```

## Security

This server grants an MCP client full control of the desktop it runs on and the ability
to capture the screen. Only connect trusted clients, and be deliberate about which
machine you run it on.

## License

MIT — see [LICENSE](LICENSE).
