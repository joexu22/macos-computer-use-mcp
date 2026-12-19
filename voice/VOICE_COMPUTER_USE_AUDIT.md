# Voice-to-computer-use: consolidated audit

Working synthesis, 2026-12-16. Goal: translate spoken intent directly into computer-use actions, with voice as the primary interface and reliable control of the intended terminal. The audits were read-only; their findings are recommendations to verify against the current code, not claims that fixes or tests have been completed.

## Direction

Build on the existing Gemini Live session, dispatcher, native controller and HUD. The Cursor/GPT and Claude audits agree that a new agent framework or MCP migration is not needed for the first implementation. Keep the direct single-brain path; the optional planner is useful but is not a prerequisite. Preserve the existing hotkeys, kill switch, audio pre-roll and feedback while repairing the action layer.

Today, microphone audio and screen frames go to Gemini Live; function calls return through the dispatcher to MacController, then results drive model and HUD feedback. The voice path does not currently use the separate MCP server. Relevant entry points: voice/src/voice_control/live_agent.py, tools.py, actions.py, audio.py and hotkeys.py.

## Shared priorities

### 1. Target and retain the intended terminal

The audits identify no first-class terminal session or target. run_in_terminal uses Terminal.app without a selected tab, while run_shell_command starts a fresh shell per call; generic typing acts on the focused window. That makes interactive CLIs, follow-up turns, working directory, environment and focus changes unreliable. Distinguish an existing interactive target, visible execution, background execution and typing without submission. Ask when the target is ambiguous rather than silently switching contexts.

Add a small terminal backend with explicit session identity and operations to inspect/list, open or select, send input, read bounded output, check readiness and focus. Keep session state across turns and verify the target immediately before input. Support only backends whose identity and output can be observed; do not claim support based solely on a window title. See actions.py:394-483 and tools.py:222-241.

### 2. Separate submission from completion

A posted keystroke or submitted command is not proof of completion. Replace string/regex outcome inference with a structured result carrying status, action ID, target, output, exit code where available and verification evidence. Model and HUD should distinguish submitted, running, completed, failed, refused, interrupted, dry-run and unverified. Stop dependent actions after failure or interruption and obtain a fresh observation before continuing. See live_agent.py:83-104 and actions.py:434-483.

### 3. Close safety and cancellation gaps

Apply one action policy consistently to terminal execution, text entry and key submission. The Claude audit identifies paths that can bypass confirmation and a self-window guard that relies on a title; verify these findings and close them before widening terminal control. Confirmation should be tied to a human-controlled channel, not model-generated keystrokes or shared terminal input. A kill switch must cancel running work, not merely stop future actions; use bounded execution, isolated stdin and process-group cleanup where applicable.

### 4. Make spoken turns reliable

Use an ordered audio sender and explicit turn/action IDs. Handle interruption, cancellation and stale work; do not replay an action whose execution may already have occurred after reconnection. Stop or replan a batch on failure, and refresh observations between dependent actions. Handle session resumption and server go-away or tool-cancellation events. Keep confirmation usable hands-free without allowing the model to approve itself.

### 5. Verify with mocked tests

Cover a synthetic spoken turn through a fake Live session, ordered audio and function responses; terminal target selection and continuity; visible submission versus actual completion; focus changes and unavailable targets; first-call failure in a multi-call batch; interruption and cancellation; dry-run and confirmation across input routes; reconnect without duplicate execution; and stale screen-element IDs. Mock subprocesses, sessions, Accessibility observations and Quartz events so regression tests do not control the real desktop.

## Audit sources and status

Cursor/GPT: read-only audit completed in the Cursor conversation. Claude: read-only CLI audit completed; captured at /tmp/voice-claude-audit.txt. Grok/xAI and AGY/Gemini: requested read-only CLI audits are in progress; their findings will be incorporated below when available.
