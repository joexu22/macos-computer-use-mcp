# Robotic Computer Use Through JEPA: Discrete Intent-to-Action Control for macOS

<p>
  <a href="https://colab.research.google.com/github/joexu22/macos-computer-use-mcp/blob/main/jepa_control/notebooks/Robotic_Computer_Use_JEPA_Colab.ipynb">
    <img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab">
  </a>
  &nbsp;
  <a href="jepa_control/docs/results.html">Interactive D3.js Scientific Results</a>
  &nbsp;·&nbsp;
  <a href="ROADMAP.md">L1 → L4 Autopilot Roadmap</a>
</p>

> **Treating a personal computer as a robotic plant** — mapping raw multimodal user inputs (mouse, keyboard, trackpad, screen, voice) onto an extensible **Discrete Action ISA** (HID → OS/Accessibility → Compiled/Kernel) controlled by a sub-millisecond JEPA world model.

## Abstract

Current vision-language computer-use agents rely on cloud VLM loops that incur 1–4 second latency per action, hallucinate completion without verifying state transitions, and gate real-time voice control (such as OpenAI Skydive) behind $100–$500/mo tiers. This repository explores an alternative formulation: **computer use as robotic control**. A desktop operating system is a deterministic robotic environment whose sensors are the framebuffer, Accessibility tree, and audio/camera streams, and whose actuators are a layered **Discrete Action Instruction Set Architecture (ISA)** spanning raw HID events (Layer 0), OS/Accessibility semantics (Layer 1), and compiled/shell/kernel-extensible primitives (Layer 2).

Building on **INTACT-JEPA** (*Isomorphic Intent-to-Action Learning*), we train a joint-embedding predictive world model on reward-free `(obs_t, action_t, obs_{t+1})` desktop trajectories to predict discrete ISA commands directly from `(current_state, goal_intent)` with **zero action search**. On our initial `DesktopBench-v0` micro-benchmark (Apple Silicon MPS), a compact Discrete-ISA INTACT-JEPA reaches **100.0% closed-loop Macro Success Rate** (up from 0.8% untrained) with **0.00 bin click error** at **0.84 ms median inference latency** (~3,000× faster than cloud VLM round-trips).

## Repository Components

| Module | Role in the Architecture |
| --- | --- |
| [`jepa_control/`](jepa_control/README.md) | **JEPA World Model & Benchmark** — Layered Discrete Action ISA (`isa.py`), `DiscreteIntactJEPA` (`model.py`), `DesktopBench-v0` closed-loop benchmark (`benchmark_env.py`, `train_eval.py`), and passive macOS trajectory recorder (`recorder.py`). |
| [`voice/`](voice/README.md) | **Voice Front-End ("Cheap Skydive")** — Pay-as-you-go Gemini Live voice + live gridded screenshots + native macOS click-through HUD & highlight overlay + optional `--hands-free` VAD and experimental `--two-brain` planner. |
| `server.py` + `mac_input.c` | **Zero-Dependency Actuator Layer (MCP)** — Pure-stdlib Python MCP server + ~90-line CoreGraphics C helper for local or remote (SSH/HTTP) macOS desktop actuation. |
| [`research/`](research/README.md) | **Reference Submodules** — Clicky (`ai-waifu`, native Swift overlay & ScreenCaptureKit), `self-operating-computer`, `eigent`, and `py-gpt`. |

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
