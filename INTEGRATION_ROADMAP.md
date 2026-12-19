# OpenSkyDrive and Open Voice Cursor integration roadmap

Review date: 2026-12-18.

Recommendation: keep our Python/Gemini voice assistant and native actuator. Adapt Open Voice Cursor's action lifecycle, fresh-target checks, capture pipeline, and test patterns; adapt OpenSkyDrive's native echo cancellation, interruption state machine, and drawing tools. Start with reliable execution and observations, then measure speed improvements. A full Swift/Rust rewrite is not justified by this review.

## Scope and evidence

This is a source review, not a runtime comparison. I inspected implementation files, tests, architecture/setup documentation, and licenses through GitHub, and compared them with our current working tree. Neither upstream app was installed, built, or benchmarked. “Implemented” below means present in the inspected source, not independently proven on this Mac.

| Project | Pinned revision | Architecture | Reuse license |
| --- | --- | --- | --- |
| [OpenSkyDrive](https://github.com/OpenSkyDrive/openskydrive/tree/8626878ea52bf23525c954860b02d04da519734b) | `8626878ea52bf23525c954860b02d04da519734b` | Rust workspace; realtime audio/image session; native macOS capture, input, overlay, audio | MIT OR Apache-2.0; MIT is an available option |
| [Open Voice Cursor](https://github.com/voice-cursor/open-voice-cursor/tree/6f55d467a421d04ded34d3349d9009d9ce38d51b) | `6f55d467a421d04ded34d3349d9009d9ce38d51b` | Swift app; voice transcription feeds a separate screenshot/action model loop | MIT |
| Our system | HEAD `70097655c4729be42f1948b2bbafd4b6fb967e55` **plus existing uncommitted changes** | Python Gemini Live voice frontend, PyObjC/Quartz, separate stdlib MCP server | MIT |

The local comparison includes the in-progress Live Interactions/full-duplex changes. Those changes were not overwritten. This roadmap complements the [existing voice audit](voice/VOICE_COMPUTER_USE_AUDIT.md), especially its terminal targeting and action-result findings.

## How the two systems work

### OpenSkyDrive: realtime conversation with streamed command batches

Microphone PCM and screenshots go to a realtime model. Speech comes back alongside tool calls containing a small command language. `LineStream` incrementally extracts complete lines from the tool call's JSON `commands` string, allowing the first command to execute before the full arguments arrive. A serial worker executes commands and sends a batch report plus a fresh screenshot back. The runtime associates batches with turns, rejects obsolete work, and releases held input after interruption or failure. See [line streaming][osd-lines] and [live runtime][osd-live].

Useful implemented details:

- **Native echo cancellation:** an `AVAudioEngine` with voice processing enabled, microphone resampling, and short playback buffers. This is acoustic echo cancellation, whereas our current speaker gate suppresses listening during playback in energy-VAD mode. [Audio implementation][osd-audio]
- **Noise-aware interruptions:** sound pauses work immediately; transcripts decide whether to resume or interrupt permanently. However, its current classifier treats non-ASCII words as noise and uses English filler/acknowledgement lists. Adapt the state machine, not that language restriction. [Speech gate][osd-gate]
- **Direct ScreenCaptureKit screenshots:** `SCScreenshotManager` captures the main display into memory, with application exclusions and regional zoom. This is an on-demand capture implementation, not a continuous zero-copy stream. [Capture implementation][osd-capture]
- **Description-based target finding:** a separate vision request resolves targets such as “the search field”; the executor checks interruption and pointer movement before using results. Useful for canvases and inaccessible controls, with an extra model round trip. Its accuracy comments are not independent benchmarks. [Locator][osd-locate], [execution integration][osd-live]
- **Rich overlays:** circles, rectangles, lines, polylines, arcs, labels, identifiers, and clearing. Our existing AppKit overlay can gain these primitives. [Scene model][osd-scene]
- **Operational features:** changed-screen upload pacing, recent-transcript carryover on renewal, permission diagnostics, packaged app identity, and local session logs. Typed text is length-redacted, but spoken transcripts are logged. [Runtime][osd-live], [batch utilities][osd-batch], [session logs][osd-logs]

Its published roadmap still lists Gemini Live support as future work. There is no completed Gemini adapter to transplant. [README][osd-readme]

### Open Voice Cursor: transcription followed by a tightly controlled action loop

Voice is transcribed into complete instructions; `LiveBrain` sends the latest screen and task context to an action model. It parses command lines as they stream, checks the proposed action locally, posts native input, and observes again. OpenAI turns use a persistent Responses WebSocket and `previous_response_id` chaining; full-context HTTPS requests are a fallback. The OpenAI profile permits up to six command lines per response. This is a useful executor reference, but it is not equivalent to our duplex spoken conversation. [Architecture][ovc-architecture], [commands/profiles][ovc-commands], [transport][ovc-socket]

Useful implemented details:

- **Revocable input gate:** an incrementing ticket invalidates queued and late actions. Ticket validation and native event posting share a lock, preventing a stop from racing between the check and the post. Drag release is tied to gate revocation. [Executor][ovc-executor]
- **Pre-action target checks:** compare display/window identity, the local pixel patch around a click, frontmost application, and accessible keyboard focus. Reject stale proposals and abandon the rest of that reply. These are preconditions, not proof that a task succeeded. [Target checks][ovc-safety], [executor][ovc-executor]
- **Continuous local capture:** a main-display `SCStream` runs at up to 30 FPS, retains recent native frames, and produces a smaller model image. Cursor pixels and the app's own windows are excluded. Idle-frame notifications distinguish an unchanged screen from a dead capture. Thirty local frames per second does not mean thirty uploads per second. [Capture][ovc-screen]
- **Action ledger and final verification:** queued/sent/partial/refused/cancelled/verified records; pause/continue preserves what actually ran; a bounded, input-free final observation checks completion. The ledger explicitly distinguishes macOS accepting input from a verified result. [Ledger][ovc-ledger], [task loop][ovc-brain]
- **Bounded memory:** short notes, selected earlier screens, and limited image chains keep useful context without unbounded history. [Ledger][ovc-ledger], [earlier screens][ovc-earlier], [transport][ovc-socket]
- **Strong regression scenarios:** fake-screen/fake-model tests cover late replies, connection loss after an action, stale targets, and interruption races. These cases are particularly valuable to port to our test suite. Their presence does not establish that they passed here. [Socket tests][ovc-socket-tests], [target tests][ovc-guard-tests], [interruption tests][ovc-race-tests]

Important boundaries:

- The current takeover detector pauses on **Esc**, not every mouse move or ordinary keystroke; speech also holds execution. OpenSkyDrive has a different mouse/keyboard takeover policy. Decide our policy explicitly rather than combining contradictory behaviors. [Takeover detector][ovc-takeover]
- Unreadable Accessibility targets can still execute upstream. We should explicitly report missing verification evidence and define which operations may proceed; do not interpret this as full focus verification. [Architecture][ovc-architecture]
- Local-model mode is **experimental and typed-only**: one image and one command per turn, buffered until normal stream completion, a smaller command set, and a turn limit. It is not a complete offline voice assistant. [Local setup][ovc-setup], [profiles][ovc-commands]
- `response.steer` is an offline-tested, disabled experiment, not a working production dependency to adopt. [Architecture][ovc-architecture]

### Performance evidence we can and cannot use

Open Voice Cursor reports a 912 ms median gap between hits for its Quick profile, from three small Speed Grid runs. The page documents different builds, model effort/tier choices, and setup errors; the results are author-run and not a general performance guarantee. “OpenSky” in that comparison is `saadkamal/opensky`, **not OpenSkyDrive**. OpenSkyDrive's game demos are also not an apples-to-apples benchmark against our system. [Benchmark conditions and results][ovc-arena], [OpenSkyDrive demos][osd-readme]

Use these projects to design experiments. Do not promise their latency or copy provider-specific model IDs, effort values, transport events, or service-tier settings without checking the actual API/account during implementation.

## What our code already has, and the gaps to close

| Area | Current evidence | Integration decision |
| --- | --- | --- |
| Voice and transport | `live_agent.py` has legacy Gemini Live and Live Interactions paths, reconnect handling, PTT, and persistent listening | Retain Gemini and both supported paths; share execution policy beneath them |
| Native actions | `actions.py` already posts Quartz input; voice calls it directly rather than through `server.py` | Keep direct execution; avoid inserting MCP serialization into the voice hot path |
| Grounding | `a11y.py` gives us Accessibility/SoM; `browser.py` gives direct browser operations | Preserve these advantages; use vision as fallback, not a replacement |
| SoM identity | `capture_som_elements()` replaces one global numbered map; `click_element()` reads the latest map | Bind element IDs to a particular observation; a newer screenshot must not silently change what an old ID means |
| Capture | `screen.py` invokes `screencapture`, writes a temporary JPEG, then decodes/resizes/re-encodes it; AX traversal happens before capture | Replace the hot path with in-memory capture and an observation snapshot; measure AX/pixel skew |
| Interruption | Server interruption events clear audio; Interactions queue tuples contain only call ID/name/args; PTT clears audio and resets the boolean kill switch | Add task/turn generations; invalidate queued and in-flight old work even after a new turn resets the stop flag |
| Failure propagation | Legacy receive loop continues iterating a function-call batch after an error; Interactions worker continues consuming queued calls | Cancel dependent remainder on failure/refusal/interruption; report skipped calls back to the provider |
| Results | Dispatcher usually returns strings; `_tool_outcome()` infers success with regexes | Introduce typed action results and separate execution status from verification evidence |
| Verification | Optional planner takes before/after screenshots, but the before image has a grid and the after does not; default SoM annotation remains on | Compare consistent raw pixels, exclude overlays/cursor, and verify explicit outcomes; pixel difference alone proves neither success nor failure |
| Hands-free | `audio.py` uses `sounddevice`, energy VAD plus a speaker gate, or raw continuous mic for duplex | Add native AEC as an optional backend; preserve PTT, pre-roll, cues, and provider-specific sample rates |
| Terminal tasks | Background shell is a new process per call; visible Terminal submission does not retain a first-class tab/session or prove completion | Preserve the existing terminal roadmap; neither upstream supplies a drop-in persistent terminal backend |
| Feedback | Existing HUD, glides, rings, toasts, and procedural sound effects | Extend with honest task states and drawing/answer tools; avoid rebuilding existing polish |

Local implementation references: [live loop](voice/src/voice_control/live_agent.py), [actions](voice/src/voice_control/actions.py), [dispatcher](voice/src/voice_control/tools.py), [screen](voice/src/voice_control/screen.py), [Accessibility](voice/src/voice_control/a11y.py), [planner](voice/src/voice_control/planner.py), [audio](voice/src/voice_control/audio.py).

## Proposed architecture

```mermaid
flowchart TD
    V[Microphone / PTT / typed instruction] --> P[Provider adapter: Gemini initially]
    P --> Q[Validated action proposals]
    C[ScreenCaptureKit + Accessibility snapshots] --> O[Observation store: frame ID, geometry, focus, elements]
    O --> P
    O --> G[Execution gate: current turn + target checks]
    Q --> G
    U[Speech / stop / takeover / capture failure] --> G
    G --> E[MacController + browser and terminal backends]
    E --> L[Action ledger and outcome verification]
    L --> P
    L --> H[HUD / speech / local trace]
    E --> C
```

Introduce small Python contracts before new frameworks:

- `Observation`: immutable `frame_id`, capture/checked timestamps, display ID and bounds, image dimensions, raw-frame signature, app/window/focus identity, and an observation-scoped element map. Capture pixels and AX metadata close together; reject or refresh inconsistent snapshots.
- `ActionProposal`: session/task/turn generation, provider call ID, action ID, observation ID, typed arguments, target, and any prerequisite action IDs.
- `ActionResult`: status (`queued`, `sent`, `partial`, `failed`, `refused`, `cancelled`, `dry_run`, `verified`), error code, target, timestamps, optional exit code, and verification evidence. Task completion is a separate state; an exit code or screen change alone need not prove the requested goal.
- `ExecutionGate`: monotonically advancing generation, bounded queue, immediate revocation, and a final check at each native event post. Cleanup releases input even after revocation. Cancel or terminate cancellable subprocess work; an already-posted event cannot be undone.
- `ProviderCapabilities`: audio modes, supported event types, incremental action support, image/coordinate limits, context continuation, and reconnect behavior. Start with the capabilities our installed Gemini SDK actually exposes.

Keep the core MCP server's zero-dependency deployment intact. If a shared boundary is useful later, expose the typed action contract through an adapter; do not make `server.py` depend on the voice package or a new native helper merely to continue working.

## Delivery sequence

Estimates are engineering effort for one developer, not commitments; native audio/signing and API compatibility are the largest uncertainties. P0–P2 form the first useful milestone (roughly 7–12 developer days). P0–P5 together are roughly 5–8 working weeks including integration time. P6 is optional and additional.

| Phase | Scope and files | Depends on | Estimate | Exit criteria |
| --- | --- | --- | --- | --- |
| **P0: establish evidence** | Add redacted timing/trace records and a reproducible baseline; `live_agent.py`, `screen.py`, proposed `trace.py`, `benchmarks/` | None | 1–2 days | Record capture/AX time, end-of-speech to first action, provider wait, queue wait, action time, verification time, p50/p95, success rate, and usage where available |
| **P1: reliable action lifecycle** | Add proposed `contracts.py`, `execution.py`, `ledger.py`; integrate `tools.py`, `actions.py`, both live loops, hotkeys and planner | P0 | 3–5 days | Old actions cannot post after revocation; first failure skips dependent calls; duplicate call delivery does not repeat input; dry-run stays distinct from sent; reconnect never blindly replays uncertain work |
| **P2: trustworthy observations** | Add ScreenCaptureKit backend, observation store and proposed `target_guard.py`; update `screen.py`, `a11y.py`, `actions.py`, planner | P1 | 3–5 days | No hot-path temp-file capture; frame-bound SoM IDs; correct Retina/bounds mapping; stale-target/focus tests pass; capture failure closes gate; raw-image verification is unaffected by HUD/cursor/grid |
| **P3: lower measured latency** | Serial action worker, bounded batches, adaptive observation/settling, changed-frame upload suppression; provider adapter extraction | P1–P2 | 3–5 days | Supported independent actions execute without waiting for unrelated work; dependent actions obtain fresh observations; p50/p95 improve against P0 without lost accuracy; malformed/truncated streams cannot trigger partial commands |
| **P4: better duplex voice** | Optional AVAudioEngine voice-processing backend; speech pause/resume state machine; `audio.py`, `live_agent.py`, config/hotkeys | P1; P2 for fresh resume | 4–7 days | Speaker playback does not repeatedly self-trigger; speech holds input promptly; meaningful corrections replace old work; noise resumes from a fresh observation; device-change and PTT fallback checks pass |
| **P5: durable tasks and daily use** | Notes, bounded final verification, pause/continue, drawing/answer HUD, trace viewer or export, permission doctor, Keychain option and app packaging | P1–P4 | 5–8 days | Continue preserves sent/uncertain actions; Done requires evidence; long-page reading survives context limits; permission/setup failures are actionable; diagnostics omit text/audio/screens by default |
| **P6: optional provider experiments** | OpenAI action/voice adapters or loopback local-vision adapter; proposed `providers/` and capability tests | P3 and stable contracts | 4–7 days per initial adapter path | Same tasks and lifecycle tests work across adapters; local mode works without cloud credentials/network calls; provider capability failures degrade clearly rather than silently |

### P0: measure without turning logs into recordings

Use monotonic timestamps and IDs to separate network/model time from capture, AX traversal, fixed sleeps, and input. Record model configuration and frame size with every benchmark. Redact action text, transcripts, URLs with sensitive parameters, and shell arguments by default; content capture should be an explicit diagnostic option. OpenSkyDrive's transcript logging policy should not become ours accidentally.

Build a small local arena with a deterministic target grid, delayed popup, and moving form, plus native TextEdit and browser-navigation tasks. Port test *scenarios* from Open Voice Cursor; its arena page itself is not included in the inspected file tree, and `Scripts/arena-race.py` renders a replay rather than providing that test environment.

### P1: the first implementation PR

Make the queue item carry the generation and observation reference. Route all action paths—including planner, browser actions, visible Terminal submission, and background processes—through the same lifecycle. A new spoken turn must invalidate previous proposals before resetting listening state. Serialize event emission and recheck the generation inside the native posting boundary, not only before `asyncio.to_thread()`.

Keep an execution ledger keyed by session and provider call ID. If a connection fails after an action may have run, preserve `sent`/`partial`/uncertain evidence and re-observe; do not retry the task from its beginning. This prevents duplicate input where we can track it; it cannot guarantee exactly-once effects in arbitrary GUI applications.

Return failure/refusal/cancellation for every skipped provider call as required by that provider's protocol. Do not leave the model waiting for results that will never arrive. Replace string-based HUD success inference incrementally, preserving a compatibility formatter while callers migrate.

### P2: capture and grounding as one change

Prototype ScreenCaptureKit through PyObjC first. If callback/lifetime or performance constraints make that impractical, use a narrowly scoped Swift helper with a versioned IPC contract for capture and, later, audio. Keep action control in Python initially. Avoid binding the entire Rust or Swift application into our process.

Maintain a fast local frame stream and upload only what the provider accepts or a task needs. Our current Interactions loop explicitly caps periodic uploads at one FPS; treat this as an existing implementation constraint to verify, not a reason to limit local pre-click checks to one FPS. Benchmark CPU/memory before choosing a local frame rate.

Retain original pixels for crop/zoom and consistent signatures; annotate only the provider image. Attach display origin/scale and coordinate space to every frame. Our 0–1000 coordinates differ from the upstream cloud profiles' image pixels; convert explicitly, reject nonfinite/out-of-bounds inputs, and map the 1000 endpoint to a valid location. Initially support the main display and stop/reacquire when its layout changes; multi-display targeting is separate work.

Use AX element identity when available, then window/focus and local pixel checks. Require a new observation after app/window changes before dependent typing. An unreadable focus is missing evidence, not a matching focus. Sensitive-field and blocked-window exclusions should apply to images and AX metadata as well as input.

### P3: optimize the existing Gemini path before a new protocol

Gemini already uses persistent live sessions. Adding a WebSocket is therefore not, by itself, a new speed improvement. First remove capture subprocesses, unnecessary sleeps and repeated unchanged uploads, and decouple receiving provider events from action execution in both paths.

Replace fixed 200/600 ms waits with a bounded “new frame / stable window / readiness” check. Permit small bounded batches only when later actions do not depend on unseen results. Begin conservatively with one action for state-dependent steps; increase the limit based on measurements, not because Open Voice Cursor uses six.

For incremental action parsing, first establish whether the installed provider API exposes complete actionable units early enough. Preserve structured function calls unless an A/B test justifies an alternative. If adding line-based commands, use a strict parser, length/action limits, complete-line framing, explicit stream termination semantics, and rejection of late/truncated data. Partial JSON/tool arguments must never be executed merely because they look nearly complete.

### P4–P6: reuse selectively

Native AEC should include assistant speech and sound effects in the playback reference, resample correctly for our separate microphone/speaker rates, and have a tested device-change fallback. Keep the existing hotkeys and pre-roll. Use provider speech events or a multilingual-capable detector; do not copy OpenSkyDrive's ASCII-only transcript classification. Speech holds actions immediately, while transcript interpretation decides whether to replace the task or resume it under a new generation.

Carry bounded notes and the action ledger across provider context renewal. Revalidate visual targets after every resume. Add an input-free final-check mode that returns verified, unverified, failed, or needs-input; bounded retries should never become an infinite verification loop.

Extend `overlay.py` with shape IDs, expiry and clearing, plus an answer bubble if useful. Add these after action correctness; our current glides, cues and HUD already cover much of the visual experience.

P6 should be a provider adapter experiment, not a reason to replace Gemini. Open Voice Cursor's local profile offers a sensible starting point: one screenshot, one command, normal stream completion required, a bounded turn count. Offline speech recognition and speech synthesis remain separate work; adding a local vision endpoint alone does not make our assistant offline.

## Validation and release gates

All numerical goals below are proposed acceptance targets to calibrate against P0, not measured results.

| Test | Required behavior / proposed target |
| --- | --- |
| Cancellation race | No old-generation event posts after revocation commits; held buttons are released. Target local stop-to-release p95 below 100 ms under normal load |
| PTT/new speech during tools | Old queued calls stay cancelled even if a new turn clears the legacy stop flag; late speech/results cannot resurrect them |
| Connection lost after click/type | No automatic repeat of a possibly executed action; retain ledger and take a new observation |
| Failed first call | Subsequent dependent calls are cancelled and acknowledged to the provider; no false success toast |
| SoM refresh | An ID from frame A cannot resolve against frame B's global numbering; app/window change invalidates the target |
| Moving target/popup/focus switch | Stale click/type is refused; task replans from fresh state; test both AX-readable and AX-unreadable controls |
| Geometry/capture | Retina/scaled display, main-display change, idle frames, delayed frames, capture loss, crop transforms and overlay exclusion |
| Parser/stream | Split Unicode, escaped newline, oversized line, incomplete JSON, EOF, prose after notes and late cancelled chunks cannot become unintended input |
| Completion | Posted input alone cannot produce verified Done; nonzero shell exit and visible Terminal submission have distinct outcomes |
| Hands-free | Playback, cough/noise, meaningful interruption, multilingual speech, device unplug/reconnect, and PTT override |
| Performance | At least 10 repeatable runs per core task/configuration; report failures and p50/p95. Initial goal: at least 25% lower median end-of-speech-to-first-action latency than P0, without lower completion accuracy |
| Grounding | Initial target: at least 95% target hits on the controlled grid and zero unintended form-submit actions in the adversarial fixtures; report raw counts and sample size |
| Resource use | Bound frame retention, action queue, trace files, notes and image context; report CPU/memory and uploaded images for an idle versus active session |

Offline tests should use fake frames, model streams, clocks, input sinks, and subprocess handles. Keep desktop-controlling tests separate and explicit; our existing `test_voice_control.py` includes real screen capture and local system interactions, so it is not an entirely mocked suite.

The persistent terminal backend from the earlier audit remains an independent requirement: establish terminal/tab/session identity and readiness, preserve context across turns, and verify immediately before input. Neither project reviewed here eliminates that work. The same applies to browser task-space isolation: retain our semantic browser route and add an Ego-aware adapter if broader browser integration is pursued.

## Reuse and maintenance policy

Reimplement the small lifecycle/data contracts in Python and port the relevant regression cases. Prefer adapting macOS framework patterns over vendoring entire apps. Direct code reuse is most plausible for an isolated native capture/audio helper or narrowly scoped parser/geometry utilities, after checking their dependencies and benchmarking the bridge overhead.

If copying substantial code, retain copyright/license notices and record source revision, file, and modifications in a third-party notice. OpenSkyDrive offers the [MIT license][osd-license] as well as Apache-2.0; Open Voice Cursor uses [MIT][ovc-license]. Keep any future reference checkout pinned and inert. This review downloaded selected source files to a temporary research directory; it did not add submodules, build upstream code, or change runtime dependencies.

The first three deliverables should be: **typed results and revocable execution; in-memory, frame-bound observations; measured latency improvements with regression fixtures**. Voice AEC and richer interaction can then build on a reliable base.

[osd-readme]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/README.md
[osd-lines]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/crates/osd-engine/src/line_stream.rs
[osd-live]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/crates/openskydrive/src/live.rs
[osd-audio]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/crates/osd-audio/src/voice_processing.rs
[osd-gate]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/crates/openskydrive/src/gate.rs
[osd-capture]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/crates/osd-capture/src/macos.rs
[osd-locate]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/crates/osd-engine/src/locate.rs
[osd-scene]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/crates/osd-overlay/src/scene.rs
[osd-batch]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/crates/openskydrive/src/batch.rs
[osd-logs]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/crates/openskydrive/src/session_log.rs
[osd-license]: https://github.com/OpenSkyDrive/openskydrive/blob/8626878ea52bf23525c954860b02d04da519734b/LICENSE-MIT
[ovc-architecture]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/docs/architecture.md
[ovc-commands]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Sources/LiveBrain/Commands.swift
[ovc-socket]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Sources/LiveBrain/LiveSocket.swift
[ovc-executor]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Sources/LiveBrain/Executor.swift
[ovc-safety]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Sources/LiveBrain/Safety.swift
[ovc-screen]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Sources/LiveBrain/Screen.swift
[ovc-ledger]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Sources/LiveBrain/Ledger.swift
[ovc-brain]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Sources/LiveBrain/LiveBrain.swift
[ovc-earlier]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Sources/LiveBrain/EarlierScreens.swift
[ovc-socket-tests]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Tests/LiveBrainTests/SocketTests.swift
[ovc-guard-tests]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Tests/LiveBrainTests/QuickGuardTests.swift
[ovc-race-tests]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Tests/AppTests/InterruptionRaceTests.swift
[ovc-takeover]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/Sources/MacDesktop/Takeover.swift
[ovc-setup]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/docs/setup.md
[ovc-arena]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/docs/arena.md
[ovc-license]: https://github.com/voice-cursor/open-voice-cursor/blob/6f55d467a421d04ded34d3349d9009d9ce38d51b/LICENSE
