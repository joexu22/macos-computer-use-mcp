# Desktop Autopilot Roadmap (L1 → L4)

> Inspired by how Tesla built Autopilot / FSD: ship a **genuinely useful daily driver first** (deterministic perception + reliable actuators), run **Shadow Mode** to collect real human trajectories & disengagements, and graduate into a **sub-millisecond local JEPA motor policy** once perception and data are real.

---

## Stage 1 — L1 Assistive Driver *(Current Priority — Pure Systems Engineering)*

**Goal:** A fast, rock-solid daily-driver Skydive/Clicky alternative on macOS for pennies per session, with near-zero click misses.

- [x] **Voice-first Gemini Live loop (`voice/`)** with 320ms audio pre-roll, `--hands-free` energy-VAD + speaker echo gate, auto-reconnect, and double-`Esc` kill switch.
- [x] **Native macOS floating HUD & highlight overlay (`overlay.py`)** — click-through across all Spaces, excluded from `screencapture` (`NSWindowSharingNone`).
- [x] **macOS Accessibility UI tree (`a11y.py`)** — live `AXUIElement` extraction of interactive buttons, links, and fields.
- [x] **Set-of-Mark (SoM) numbered overlays (`click_element(id)` / `type_into_element(id, text)`)** — draw crisp `[1]`, `[2]`, ... badges on screenshots sent to Gemini so the model clicks exact Accessibility element centers by ID instead of guessing raw `(x, y)` pixels.
- [x] **Direct Browser Control (`browser.py`)** — active-tab navigation, tab listing, and tab switching for Safari & Google Chrome without fragile toolbar clicking.
- [ ] **Zero-copy ScreenCaptureKit** (porting patterns from `research/ai-waifu/`) — replace `screencapture` subprocess calls with low-latency in-memory frames.

---

## Stage 2 — L2 Shadow Mode *(The Personal Data Engine)*

**Goal:** Passively turn everyday Mac usage and AI corrections into a high-signal trajectory dataset.

- [ ] **Always-on Shadow Mode recorder (`jepa-record` v2)** — `CGEventTap` + ScreenCaptureKit + `AXUIElement` logging `(frame_t, discrete_ISA_action, frame_{t+1})` locally to `.npz` / Parquet.
- [ ] **Disengagement / takeover capture** — whenever the user hits `Esc×2` or physically grabs the mouse to correct the AI, tag that episode + human recovery as a priority training example.
- [ ] **Real-world benchmark harness** — move beyond synthetic `DesktopBench-v0` onto **ScreenSpot-v2 / ScreenSpot-Pro** (real macOS/web grounding) and **OSWorld** (real multi-step desktop tasks).

---

## Stage 3 — L3 Hybrid Autopilot *(Where JEPA Earns Its Keep)*

**Goal:** Replace slow, costly cloud VLM micro-actions (~1–4s) with a **<10 ms local JEPA motor policy** on Apple Silicon.

- [ ] **Pretrained high-res vision backbone** — replace the 64×64 ConvNet in `jepa_control/model.py` with frozen **DINOv2 / SigLIP / V-JEPA 2** spatial patch tokens (512–1024px) so tiny UI text and icons are crisp.
- [ ] **Discrete-ISA INTACT-JEPA fine-tuning** — train on public GUI datasets (ScreenSpot / Mind2Web / OSWorld) + personal Stage 2 Shadow Mode episodes.
- [ ] **Cortex + Cerebellum split** — cloud Voice/LLM (~0.5 Hz) handles language & high-level sub-goals; local INTACT-JEPA (~30–60 Hz, $0) handles fast reactive clicking, scrolling, dragging, and familiar app navigation.

---

## Stage 4 — L4 Full Local Desktop Autopilot *(Replacement Layer)*

**Goal:** Private, $0/mo, continuous vision-based autopilot for macOS.

- [ ] **Predictive safety gating** — before executing an action $a_t$, simulate $\hat{z}_{t+1} = P(z_t, a_t)$ in latent space to detect unintended or destructive state transitions before clicking.
- [ ] **Full Layered ISA (HID → OS/AX → Compiled/Kernel)** — fluidly mix universal HID control, semantic Accessibility/Apple Events, and atomic compiled/shell/syscall primitives.
- [ ] **Remote Mac autopilot** — drive another Mac over SSH/HTTP via `server.py --http` using the exact same voice + JEPA control loop.
