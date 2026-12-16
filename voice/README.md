# voice-control (Skydive-lite for macOS)

A lightweight, voice-activated macOS computer-use assistant powered by the **Gemini Live API** (`google-genai`), native **Quartz** input events, and **PortAudio** (`sounddevice`).

## Features

- **Push-to-talk voice (`Control + Option + Command`)**: Hold to speak; streams 16 kHz PCM audio + live screen frames straight to Gemini Live and plays back 24 kHz spoken responses.
- **Retina-safe computer use**: Click, double-click, right-click, drag, scroll, type Unicode text, press shortcuts, open apps, and open URLs using normalized `0..1000` screen coordinates.
- **Safety & interruption**:
  - **Double-tap `Esc`** anywhere to trigger the instant kill switch (cuts off audio & aborts actions).
  - **Barge-in**: Holding `Control + Option + Command` immediately silences the assistant and starts a new turn.
  - **Sensitive shortcut guard**: Prompts `[y/N]` before `Cmd+Q`, `Cmd+Backspace`, etc.
  - **`--dry-run` mode**: Test voice + vision tool calls without touching your mouse or keyboard.

## Quick Setup

1. **Set your Gemini API key**:
   ```bash
   cp .env.example .env
   # Edit .env and set GEMINI_API_KEY=...
   ```
2. **Install dependencies**:
   ```bash
   uv sync
   ```
3. **Check macOS permissions**:
   ```bash
   uv run voice-control --check-permissions
   ```
   Grant your Terminal app access in **System Settings → Privacy & Security** for:
   - **Accessibility** (required for global hotkeys + mouse/keyboard control)
   - **Screen Recording** (required for live screen frames)
   - **Microphone** (required for voice input)

## Usage

```bash
# Safe dry-run first (logs actions without clicking/typing)
uv run voice-control --dry-run

# Live voice + computer use
uv run voice-control

# Optional: text-only mode (no mic/speaker)
uv run voice-control --text-only --dry-run

# Optional: override model
uv run voice-control --model gemini-4-live
```
