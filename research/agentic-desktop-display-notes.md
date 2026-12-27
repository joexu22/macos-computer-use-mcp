# Agentic Desktop Display — Research Notes

- **Date:** December 27, 2026
- **Status:** Theoretical / parked — saved so a future AI (or contributor) can pick up the project cold.
- **Related:** [Issue #1](https://github.com/joexu22/macos-computer-use-mcp/issues/1) (`--two-brain` planner latency & UI grounding gaps; Stage 1 Set-of-Mark badges and direct browser control landed in commit `b538186`).

---

## Core Thesis

Treat the desktop display as a **first-class UI/UX interface shared between humans and AI agents** — high-fidelity structured state and parallel human+agent collaboration — rather than brittle screenshot-and-click loops or purely headless APIs.

---

## High-Level Mental Model: Brain 1 (Duplex Voice Agent)

Solving Issue #1 isn't just about cutting click latency — it's about making the whole agent system work in concert around a **fluid, full-duplex conversation**:

1. **Duplex Voice as the Conversational Front Door (Charisma = Timing + Shared Grounding)**
   - The part the user actually enjoys interacting with is the live conversation. "High charisma" isn't just tone of voice; it comes from fluid turn-taking, natural mid-task interruption/course-correction, and shared awareness of what's on screen.
   - This is why Issue #1's **blocking handoff** is a core UX failure: the moment Brain 1 goes silent while Brain 2 clicks through a task, the conversational rhythm breaks.

2. **Shared Understanding, Asymmetric Machine Mastery**
   - Human and agent share the same language, intent, and visual workspace so the user doesn't have to over-explain.
   - Beneath that shared surface, the agent knows how to operate the machine far more deeply than the user needs to — translating casual intent into the right commands, APIs, shortcuts, or UI actions.

3. **Persistent Context & Longitudinal Memory**
   - An underrated part of what makes a Skydive-style companion feel special is **persistent context on the individual**: holding both the long-session working thread (everything the user just did alongside everything the agent did) and durable familiarity with the person over time.
   - Engineering constraint: long-session context grows noisy and slow, so the architecture needs clean memory compaction/retrieval that keeps personal context rich without adding latency to the duplex voice loop.

---

## High-Level Mental Model: Brain 2 (Operational / Machine Brain)

Rather than acting like an outside macro bot guessing pixels on glass, Brain 2 should be modeled along three axes:

1. **Computational Processes, Data, and Programs (SICP Underneath)**
   - At its core, Brain 2 is doing **data manipulation**. The pixels on screen are just a visual projection of underlying data structures and running processes.
   - Across the major superset categories of real user work — documents/writing (Word), structured math/modeling/accounting (Excel), and real-time interactive visuals (gaming) — Brain 2 should understand the underlying data and processes, not just surface UI coordinates.

2. **The Display as Physical Actuation (Robotics for Human Vision)**
   - At the output layer, coordinating light and layout on a computer display through an API is topologically a **robotics control problem** aimed at human eyes and attention (analogous to optics/telescopes in astronomy, with brain-computer interfaces like Neuralink as the far-future limit of HCI).
   - Because the visual output is the primary channel back to the human, Brain 2 needs a physical/perceptual model of what it is presenting — not just blind UI actuation.

3. **Operating Like the OS / Distribution Owner**
   - Brain 2 should operate with the depth and coherence of the **product owner / designer of that specific computer distribution** — understanding how the OS schedules processes, stores state, and composites the display.
   - This ties directly back to OS choice: owning an opinionated Linux distribution/compositor (like Omarchy/Hyprland) gives Brain 2 native structural leverage that macOS and Windows restrict behind thin accessibility APIs.

---

## Prior Art: Open-Source Skydive Ecosystem

How recent open-source implementations tackle latency, visual grounding, and interruptible voice handoff:

- **`Steelman-Labs/open-skydive`** — MLX Parakeet STT, lookahead/concurrent planning, Dexter-1 0.8B VLA.
- **`nafisfaysal/OpenSkydive`** — ScreenCaptureKit + Apple Vision numbered OCR labels (~88 ms local median), speak-to-interrupt.
- **`Valen-Team/open-skydive`** — Full-duplex live voice steering (Gemini Live / OpenAI Realtime / Qwen Live).
- **`UllrAI/OpenSkydive`** — Partial-plan replanning on user interrupt.
- **`Anil-matcha/open-skydive`** — Element-by-number action DSL.
- **`aezizhu/skydive-reverse-engineering`** — OpenAI Skydive native pipeline: ScreenCaptureKit + VideoToolbox H.264 + Opus over LiveKit WebRTC + `SkydiveEvents/1`.

---

## Compute vs. Durable Engineering

- **What faster/cheaper compute will likely absorb:** raw pixel grounding accuracy, OCR/VLM latency, and single-frame UI comprehension.
- **Durable engineering value:**
  1. Event-driven dirty-region diffing (only re-indexing what changed).
  2. OS-level multi-agent workspace isolation (no fighting over a single physical cursor/focus stack).
  3. Fusing compositor geometry + Accessibility/AT-SPI + terminal/editor buffers + browser DOM into one scene graph.
  4. Deterministic multi-step execution (batching instead of 1-LLM-turn-per-click).
  5. Clean, non-blocking human-in-the-loop interruption and handoff.
  6. Fast, low-latency persistent session + personal memory feeding the duplex voice layer.

---

## Adapting `ego-browser` Primitives to a Desktop Environment

[`citrolabs/ego-lite`](https://github.com/citrolabs/ego-lite) (`ego-browser`) solves human+agent UI sharing inside a browser. Its four core primitives map cleanly onto a desktop compositor:

### 1. Task Spaces → Virtual Agent Workspaces
- **Browser (`ego-browser`):** Agents share the user's logged-in session inside parallel isolated Spaces without touching the user's tabs or stealing the mouse, while remaining live-watchable.
- **Desktop equivalent:** Give each agent its own **virtual workspace or headless virtual output** inside the same authenticated OS session (sharing files, SSH keys, and running apps), with a live preview tile the human can peek at or jump into.

### 2. Structured Snapshots → Compositor-Level Scene Graph
- **Browser (`ego-browser`):** Converts pages into compact semantic text snapshots instead of spamming PNGs; captures screenshots only when visual layout matters.
- **Desktop equivalent:** Expose a compact semantic text/JSON snapshot of the display combining compositor window geometry, Accessibility/AT-SPI trees, terminal/editor state, and browser DOM.

### 3. One-Pass Script Execution (`ego-browser nodejs`) → Scriptable Desktop Runtime
- **Browser (`ego-browser`):** Agents pipe a short multi-step JS snippet (`snapshot`, `fill`, `click`, `wait`, `navigate`) that runs in one pass instead of one LLM round-trip per micro-action.
- **Desktop equivalent:** Expose a single scriptable desktop runtime (compositor IPC + UI node actions + waits) so multi-step workflows execute in one turn.

### 4. Built-In Self-Describing Contract (`ego-browser skill`) → Native Desktop Agent CLI
- **Browser (`ego-browser`):** Ships inside the browser with a CLI contract any coding agent (Claude Code, Codex, Cursor) can inspect on the fly.
- **Desktop equivalent:** Bake a self-describing CLI directly into the desktop shell so any agent can discover and drive workspaces with zero custom setup.

---

## Platform Comparison: macOS vs. Windows vs. Linux / Omarchy

- **macOS & Windows:** Built around one human, one physical cursor, and one global focus stack. Well-suited for a single-cursor voice companion, but hostile to true parallel multi-agent workspaces.
- **Linux / Omarchy ([`omacom/omarchy`](https://github.com/omacom/omarchy) — DHH's Arch + Hyprland + Quickshell desktop):**
  - Open all the way down to the Wayland compositor (**Hyprland**).
  - Keyboard-first and non-overlapping tiled by default (eliminating z-order/occlusion ambiguity).
  - Lean (`Tiny` mode) with a unified shell (**Quickshell**) and virtual/remote Hyprland screen support (**Gliff**).
  - Cleanest canvas for prototyping an **"ego-desktop"** layer.

---

## Suggested Prototype Starting Point (If Picked Up Later)

Build a minimal Hyprland IPC + virtual-output workspace manager with a single CLI exposing:
- `space create` / `space list` — isolated agent workspaces in the shared user session
- `snapshot` — compact semantic state of windows + accessibility/terminal/DOM nodes
- `run <script>` — batched multi-step execution in one pass
- `skill` — self-describing agent contract
- A live preview pane in Quickshell so the human can watch or take over any agent workspace.
