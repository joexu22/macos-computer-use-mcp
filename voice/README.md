# voice-control — Cheap Skydive for macOS

A lightweight, voice-activated macOS desktop & terminal control assistant powered by **Gemini Live Duplex 1** (`gemini-live-duplex-1` via the `v1beta` Live Interactions API; also supports `gemini-live-1` and `gemini-4-live`), native **Quartz** input events, a **PyObjC AppKit** click-through floating HUD + screen highlight overlay, and **PortAudio** (`sounddevice`).

## Features

- **Game feel**: 70 ms ease-out cursor glides, crisp crosshairs/click hitmarkers, expanding shockwaves, and a floating result toast in the HUD. Five quiet procedural 24 kHz cues mark listening, sending, action success/failure, and stop. Cues mix with speech without waiting behind it; `--mute-sfx` keeps spoken responses and silences cues.
- **Native floating HUD & screen highlight overlay**: Click-through top-center status pill (`Idle` / `Listening` / `Acting` / `Speaking` / `Stopped`) + glowing target rings & callout labels on clicks and `highlight(x, y, label)` — hidden from `screencapture` (`NSWindowSharingNone`) so Gemini always sees a clean screen.
- **Push-to-talk voice (`Control + Option + Command`) with 320ms pre-roll**: Buffers the 320ms before you finish pressing the chord so first words are never clipped, streams 16 kHz PCM audio + live screenshots to Gemini Live, and plays back 24 kHz spoken responses.
- **Persistent listening (`Control + Option + Command + Space`)**: Toggle continuous hands-free energy-VAD live, even without `--hands-free`. Either left or right modifiers work. The HUD shows “Persistent ON” / “Persistent OFF” with a quiet cue. Adding Space to held PTT cancels that manual recording without sending a turn; release the modifier chord before starting PTT again.
- **15 macOS desktop & terminal tools**: `click`, `move_mouse`, `drag`, `scroll`, `type_text`, `type_and_submit`, `press_key`, `open_app`, `open_url` (auto-targets frontmost browser or explicit `app`), `run_shell_command`, `run_in_terminal`, `get_active_app`, `list_windows`, `highlight`, `wait`.
- **Auto-reconnect & safety**:
  - Automatic session reconnect on network drops or server session timeouts.
  - **Double-tap `Esc`** anywhere for instant kill switch (silences audio, aborts actions, and turns persistent listening OFF). Toggle persistent back ON with `⌃⌥⌘ Space`, or hold `⌃⌥⌘` for a manual PTT override.
  - **Barge-in**: holding `Control + Option + Command` immediately silences the assistant and starts a new turn.
  - **Self-focus & destructive guards**: refuses to type into its own log window and prompts `[y/N]` before destructive shortcuts (`Cmd+Q`, `Cmd+Backspace`) or shell commands (`rm `, `sudo `, `git push --force`, etc.).

## Quick Setup

```bash
cp .env.example .env      # add GEMINI_API_KEY
uv sync
uv run voice-control --check-permissions
```

Grant your Terminal app access in **System Settings → Privacy & Security** for **Accessibility**, **Screen Recording**, and **Microphone**.

## Usage

```bash
# 4-second visual HUD & highlight self-demo (zero API cost)
uv run voice-control --demo

# Live full-duplex voice + floating HUD + computer use (push-to-talk default, zero-PCM keepalive)
uv run voice-control

# Start with Full-Duplex open-mic listening ON (headphones recommended; ⌃⌥⌘ Space toggles it live; Esc×2 turns it OFF)
uv run voice-control --hands-free

# Switch to Gemini Live 1 (70+ languages, turn-based with barge-in) or legacy gemini-4-live
uv run voice-control --model gemini-live-1
uv run voice-control --model gemini-4-live

# Experimental two-brain mode (delegates complex tasks to Brain 2 verified planner)
uv run voice-control --two-brain

# Adjust hands-free mic sensitivity if your room is noisy
uv run voice-control --hands-free --vad-threshold 700

# Safe dry-run (logs every tool call without clicking/typing)
uv run voice-control --dry-run

# Headless CLI mode (disable floating HUD overlay)
uv run voice-control --no-overlay

# Spoken responses without game sound effects
uv run voice-control --mute-sfx

# Run unit & local integration tests
uv run pytest -v
```
