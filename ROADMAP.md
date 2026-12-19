# Voice Assistant Roadmap

For the source-reviewed OpenSkyDrive and Open Voice Cursor integration plan, see [Integration roadmap — 2026-12-18](INTEGRATION_ROADMAP.md). It maps upstream mechanisms to our current code, with priorities, estimates, dependencies, and acceptance checks.

**Goal:** A fast, rock-solid daily-driver Skydive/Clicky alternative on macOS for pennies per session, with near-zero click misses.

- [x] **Voice-first Gemini Live loop (`voice/`)** with 320ms audio pre-roll, `--hands-free` energy-VAD + speaker echo gate, auto-reconnect, and double-`Esc` kill switch.
- [x] **Native macOS floating HUD & highlight overlay (`overlay.py`)** — click-through across all Spaces, excluded from `screencapture` (`NSWindowSharingNone`).
- [x] **macOS Accessibility UI tree (`a11y.py`)** — live `AXUIElement` extraction of interactive buttons, links, and fields.
- [x] **Set-of-Mark (SoM) numbered overlays (`click_element(id)` / `type_into_element(id, text)`)** — draw crisp `[1]`, `[2]`, ... badges on screenshots sent to Gemini so the model clicks exact Accessibility element centers by ID instead of guessing raw `(x, y)` pixels.
- [x] **Direct Browser Control (`browser.py`)** — active-tab navigation, tab listing, and tab switching for Safari & Google Chrome without fragile toolbar clicking.
- [ ] **Zero-copy ScreenCaptureKit** (porting patterns from `research/ai-waifu/`) — replace `screencapture` subprocess calls with low-latency in-memory frames.

---

