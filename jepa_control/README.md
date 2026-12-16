# Robotic Computer Use Through JEPA (`jepa_control`)

Core world-model, Discrete Action ISA, passive macOS trajectory recorder, and benchmark suite for **Robotic Computer Use Through JEPA** — treating macOS desktop controls as a layered **Discrete Action ISA**:

- **Layer 0 (HID)**: `NOOP`, `CLICK(x, y)`, `DOUBLE_CLICK(x, y)`, `RIGHT_CLICK(x, y)`, `SCROLL_UP`, `SCROLL_DOWN`, `KEY_SHORTCUT(id)`
- **Layer 1 (OS/AX)**: `FOCUS_APP(id)`, `INVOKE_AX(id)`
- **Layer 2 (Compiled/Kernel)**: `EXEC_OP(id)` *(extensible hook for deterministic compiled/shell/syscall primitives)*

## First Measured Results (`DesktopBench-v0`, Apple Silicon MPS)

Trained for **12 epochs (12.5s)** on 1,600 reward-free `(obs_t, action_t, obs_{t+1})` transitions, evaluated closed-loop (60 held-out episodes per task, **0-search direct readout**):

| Task | ISA Layer | Success Rate | Opcode Acc | Click L1 Error |
| --- | --- | ---: | ---: | ---: |
| `click_button` | Layer 0 (HID) | **100.0%** | 100.0% | 0.00 bins |
| `scroll_and_click` (2-step) | Layer 0 (HID) | **100.0%** | 100.0% | 0.00 bins |
| `focus_app` | Layer 1 (OS/AX) | **100.0%** | 100.0% | n/a |
| **Macro Average** | — | **100.0%** *(untrained: 0.8%)* | **100.0%** | **0.00 bins** |

- **Inference latency (Apple Silicon MPS):** `0.84 ms` median / `0.91 ms` p95 (~3,000× faster than cloud VLM round-trips)
- **Anti-collapse check:** `latent_std = 0.907` (healthy, no representation collapse)

## Run It

```bash
cd jepa_control
uv sync

# Run training + closed-loop DesktopBench-v0 benchmark
uv run jepa-bench --epochs 12 --episodes 1200

# Record real macOS usage trajectories into Discrete-ISA .npz format
uv run jepa-record --seconds 30 --fps 2 --out data/mac_episode.npz
```

## Benchmark Scaling Roadmap (Next Iterations)

1. **`DesktopBench-v0` (done)** — Controlled 64×64 pixel GUI sanity benchmark (1-step click, 2-step scroll+click, OS app switch) verifying zero-search INTACT-JEPA convergence and sub-millisecond readout.
2. **Real macOS passive dataset (`jepa-record`)** — Collect real `(frame_t, CGEvent/AX ISA action, frame_{t+1})` trajectories during daily Mac usage; scale encoder to ViT / DINOv2 / V-JEPA2 patch tokens with 32×32 or 64×64 spatial bins.
3. **Standard Public Computer-Use Benchmarks**:
   - **ScreenSpot-v2 / ScreenSpot-Pro** — Static GUI grounding precision across macOS/web/desktop apps (Click Accuracy @ IoU/point-in-bbox).
   - **OSWorld / OSWorld-G** — Real multi-step desktop task completion (Success Rate % + latency + cost per task).
   - **Mind2Web** — Multi-step web workflow generalization.
4. **Voice + JEPA Hybrid** — High-level voice/LLM sets the goal intent vector; local INTACT-JEPA executes discrete ISA micro-actions at >100 Hz.
