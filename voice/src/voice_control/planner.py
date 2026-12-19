"""Brain 2: Engineering-precision verified vision+reasoning desktop executor (gemini-4-neon)."""

from __future__ import annotations

import io
import json
import time
from typing import Any, Callable

from google import genai
from google.genai import types
import numpy as np
from PIL import Image

from .a11y import format_frontmost_ui
from .actions import MacController
from .screen import capture_screen
from .tools import dispatch_tool_call


DEFAULT_PLANNER_MODEL = "gemini-4-neon"

PLANNER_SYSTEM_PROMPT = """You are Brain 2: an engineering-precision macOS desktop & terminal automation executor.
You NEVER guess blindly and NEVER lie about completion. You operate in a strict Observe -> Act -> Verify loop.

Inputs you receive every step:
1. The user's GOAL.
2. A live screenshot with a cyan 0..1000 coordinate grid (100..900) AND a pink crosshair at the current cursor (x, y).
3. The macOS Accessibility UI tree of the frontmost window with EXACT normalized (x, y) centers for interactive buttons, links, and fields.
4. A list of visible windows with their normalized bounds.
5. Your step history, including the measured before/after screen pixel change percentage (`screen_change_pct`).

Rules for engineering precision:
- ALWAYS prefer exact coordinates from the Accessibility UI tree when the target element is listed there. Otherwise read the cyan 100..900 grid lines carefully.
- NEVER write `screencapture` or PIL pixel-sampling scripts via `run_shell_command`.
- For shell tasks, use `run_shell_command` (background) or `run_in_terminal` (visible Terminal window).
- For opening apps or URLs, use `open_app` / `open_url` (specify `app` when a specific browser like Safari or Chrome is requested).
- If the previous click resulted in `screen_change_pct < 0.15%`, assume the click had NO effect — inspect why and try a different coordinate, shortcut, or Accessibility element.
- NEVER return `status: "done"` unless you have VISUALLY VERIFIED on the CURRENT screenshot (or verified via a tool's exit code/output) that the goal is actually achieved!
- If the goal cannot be completed cleanly (e.g., blocked by login/CAPTCHA, missing app, or user declined a sensitive action), return `status: "failed"` with an honest, specific explanation.

You MUST output ONLY a single JSON object with this exact schema:
{
  "observation": "Concise factual description of what is currently on screen and whether the previous action worked",
  "status": "continue" | "done" | "failed",
  "action": "click" | "move_mouse" | "drag" | "scroll" | "type_text" | "type_and_submit" | "press_key" | "open_app" | "open_url" | "run_shell_command" | "run_in_terminal" | "highlight" | "wait" | null,
  "args": {},
  "summary": "When status is done or failed, a concise 1-2 sentence verified factual summary for the user"
}
"""


def compute_frame_diff_pct(
    before: bytes | np.ndarray, after: bytes | np.ndarray
) -> float:
    """Return percentage (0..100) of mean pixel change between two frames (raw RGB arrays or JPEGs)."""
    try:
        if isinstance(before, np.ndarray) and isinstance(after, np.ndarray):
            img_a = Image.fromarray(before).resize((160, 100), Image.Resampling.BILINEAR)
            img_b = Image.fromarray(after).resize((160, 100), Image.Resampling.BILINEAR)
            a = np.asarray(img_a, dtype=np.float32)
            b = np.asarray(img_b, dtype=np.float32)
        else:
            with Image.open(io.BytesIO(before)) as img_a, Image.open(io.BytesIO(after)) as img_b:
                a = np.asarray(img_a.convert("RGB").resize((160, 100), Image.Resampling.BILINEAR), dtype=np.float32)
                b = np.asarray(img_b.convert("RGB").resize((160, 100), Image.Resampling.BILINEAR), dtype=np.float32)
        diff = np.mean(np.abs(a - b)) / 255.0 * 100.0
        return round(float(diff), 2)
    except Exception:
        return -1.0


def parse_planner_json(raw_text: str) -> dict[str, Any]:
    """Parse JSON response from Brain 2, tolerating accidental markdown code fences."""
    txt = (raw_text or "").strip()
    if txt.startswith("```"):
        lines = txt.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        txt = "\n".join(lines).strip()
    return json.loads(txt)


class PrecisionPlanner:
    """Runs a strict Observe -> Act -> Verify loop on Brain 2 (gemini-4-neon)."""

    def __init__(
        self,
        *,
        api_key: str,
        controller: MacController,
        model: str = DEFAULT_PLANNER_MODEL,
        max_steps: int = 8,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> None:
        self._client = genai.Client(api_key=api_key)
        self._controller = controller
        self.model = model
        self.max_steps = max(1, min(15, int(max_steps)))
        self._on_progress = on_progress

    def execute_task(self, goal: str) -> str:
        """Execute a desktop/terminal goal with visual + Accessibility verification."""
        clean_goal = goal.strip()
        if not clean_goal:
            return "Failed: goal cannot be empty."

        print(f"\n🧠 [Brain 2:{self.model}] Starting task: {clean_goal}", flush=True)
        history: list[str] = []

        for step in range(1, self.max_steps + 1):
            if self._controller.safety.interrupted:
                return "Aborted: kill switch was activated by the user."

            if self._on_progress is not None:
                self._on_progress(step, self.max_steps, "observing...")

            frame_before = capture_screen(max_width=1280, jpeg_quality=80, annotate_grid=True)
            ui_tree = format_frontmost_ui(max_elements=45)
            windows = self._controller.list_windows()

            hist_text = "\n".join(history) if history else "(no actions taken yet)"
            user_prompt = (
                f"GOAL: {clean_goal}\n"
                f"STEP: {step} of {self.max_steps}\n\n"
                f"PRIOR STEPS:\n{hist_text}\n\n"
                f"VISIBLE WINDOWS:\n{windows}\n\n"
                f"ACCESSIBILITY UI TREE:\n{ui_tree}\n\n"
                "Decide the next single action (or return status='done' ONLY if the current screenshot/output proves the goal is complete)."
            )

            try:
                resp = self._client.models.generate_content(
                    model=self.model,
                    contents=[
                        types.Part.from_bytes(data=frame_before.jpeg_bytes, mime_type="image/jpeg"),
                        user_prompt,
                    ],
                    config=types.GenerateContentConfig(
                        system_instruction=PLANNER_SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        temperature=0.1,
                    ),
                )
                decision = parse_planner_json(resp.text or "{}")
            except Exception as exc:
                err = f"Brain 2 planning error on step {step}: {type(exc).__name__}: {exc}"
                print(f"   ❌ {err}", flush=True)
                return err

            obs = str(decision.get("observation") or "")
            status = str(decision.get("status") or "continue").lower()
            action = decision.get("action")
            args = decision.get("args") if isinstance(decision.get("args"), dict) else {}
            summary = str(decision.get("summary") or obs)

            print(f"   🧠 [step {step}/{self.max_steps}] status={status} | obs={obs[:120]}", flush=True)

            if status == "done":
                print(f"   ✅ [Brain 2] Verified done: {summary}", flush=True)
                return f"Verified done: {summary}"

            if status == "failed":
                print(f"   ❌ [Brain 2] Failed: {summary}", flush=True)
                return f"Could not complete task: {summary}"

            if not action:
                history.append(f"Step {step}: Planner returned no action. Obs: {obs}")
                continue

            if self._controller.safety.interrupted:
                return "Aborted: kill switch was activated by the user."

            if self._on_progress is not None:
                self._on_progress(step, self.max_steps, f"{action}({args})")

            print(f"   ⚙️  [Brain 2 -> {action}] {args}", flush=True)
            result = dispatch_tool_call(self._controller, str(action), args)
            result_str = str(result.get("result") or result.get("error") or result)
            print(f"      -> {result_str[:160]}", flush=True)

            # Settle briefly and measure real visual screen diff on un-annotated raw pixels
            settle = 0.65 if action in ("open_app", "open_url", "run_in_terminal") else 0.25
            time.sleep(settle)
            frame_after = capture_screen(
                max_width=1280, jpeg_quality=75, annotate_grid=False, annotate_som=False
            )
            if frame_before.raw_rgb is not None and frame_after.raw_rgb is not None:
                diff_pct = compute_frame_diff_pct(frame_before.raw_rgb, frame_after.raw_rgb)
            else:
                diff_pct = compute_frame_diff_pct(frame_before.jpeg_bytes, frame_after.jpeg_bytes)

            diff_note = f"screen_change_pct={diff_pct:.2f}%"
            if action in ("click", "drag", "scroll", "press_key") and 0.0 <= diff_pct < 0.15:
                diff_note += " (WARNING: screen barely changed; action may have missed)"

            history.append(
                f"Step {step}: {action}({args}) -> {result_str[:220]} | {diff_note}"
            )

        return (
            f"Reached max steps ({self.max_steps}) without full visual confirmation. "
            f"Last action: {history[-1] if history else 'none'}"
        )
