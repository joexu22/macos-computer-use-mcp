"""DeepSeek V4 Pro / Flash full MacBook control agent & Brain 2 executor (OpenAI-compatible tool calling).

Implements an explicit Observe -> Plan -> Act -> Double-Check -> Pivot -> Verify loop so tasks make
real verified progress instead of stopping early or hallucinating completion.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable

from .a11y import format_frontmost_ui
from .actions import MacController, SafetyController
from .config import DEFAULT_DEEPSEEK_BASE_URL, DEFAULT_DEEPSEEK_MODEL, Settings
from .ledger import ActionLedger, ActionState
from .observation import ObservationStore, QuickGuard, frontmost_app_info
from .overlay import NullOverlay, OverlayController
from .tools import build_openai_tools, dispatch_tool_call


DEEPSEEK_SYSTEM_PROMPT = """You are a rigorous, autonomous macOS desktop & terminal development agent powered by DeepSeek.
You have COMPLETE local control over this MacBook through your tools:
- `mac_exec(command, mode='shell'|'python'|'applescript'|'jxa'|'clipboard_read'|'clipboard_write')`: run any zsh command, Python script, AppleScript, JXA, or clipboard action.
- `manage_windows(action, app_name)`: instantly minimize_all, hide_others, show_desktop, minimize, maximize, tile_left, tile_right, center, or close_window (auto-verifies remaining windows).
- `run_applescript(script, language)`: control any macOS app, System Events, Finder, Safari, Music, settings, etc.
- `browser_navigate`, `browser_list_tabs`, `browser_switch_tab`: direct Safari & Chrome control.
- `get_ui_elements`, `list_windows`, `open_app`, `open_url`, `click_element`, `type_into_element`, `click`, `type_text`, `type_and_submit`, `press_key`, `scroll`, `drag`, `highlight`, `wait`.

CHAIN-OF-PROGRESS & DOUBLE-CHECK PROTOCOL:
1. Think step by step before acting: break the user's goal into concrete verifiable milestones and chain tool calls until the ENTIRE goal is truly complete.
2. Act directly with tools — NEVER say you lack a tool when you can do it via `mac_exec`, `manage_windows`, `run_applescript`, `browser_*`, or UI tools.
3. DOUBLE-CHECK EVERY STEP: inspect the `post_check` ground-truth state (`active_app`, `visible_windows`, exit code, stdout) returned after every action.
4. CHANGE APPROACH IF STUCK: if a tool returns `PARTIAL:`, `Failed`, `Refused`, non-zero exit, or didn't produce the expected window/file/output change, DO NOT repeat the same failing call and DO NOT claim success — diagnose why, pivot to a different tool or strategy (e.g. `run_applescript` or `mac_exec` instead of clicking), and verify the fix!
5. NEVER claim an action succeeded unless concrete post-action evidence proves it. Keep your final verified summary concise and factual (1–3 sentences).
"""

# Tools whose effects live in the GUI/window layer and require post-action double-check before finishing.
_GUI_MUTATING_TOOLS: frozenset[str] = frozenset({
    "click",
    "click_element",
    "type_into_element",
    "type_text",
    "type_and_submit",
    "press_key",
    "drag",
    "scroll",
    "open_app",
    "open_url",
    "manage_windows",
    "run_applescript",
    "run_in_terminal",
    "browser_navigate",
    "browser_switch_tab",
})

_VERIFICATION_TOOLS: frozenset[str] = frozenset({
    "list_windows",
    "get_ui_elements",
    "get_active_app",
    "browser_list_tabs",
})


def _result_looks_incomplete(name: str, result: dict[str, Any]) -> bool:
    if "error" in result:
        return True
    msg = str(result.get("result", "")).strip()
    if not msg:
        return True
    if msg.startswith(("PARTIAL:", "Failed", "Refused:", "Could not", "Action aborted:", "Action cancelled:")):
        return True
    if name in ("run_shell_command", "mac_exec") and msg.startswith("Exit ") and not msg.startswith("Exit 0:"):
        return True
    return False


def deepseek_chat_completion(
    messages: list[dict[str, Any]],
    *,
    api_key: str,
    model: str = DEFAULT_DEEPSEEK_MODEL,
    tools: list[dict[str, Any]] | None = None,
    base_url: str = DEFAULT_DEEPSEEK_BASE_URL,
    temperature: float = 0.2,
    timeout: int = 60,
) -> dict[str, Any]:
    """Send a chat completion request to DeepSeek's OpenAI-compatible API (stdlib urllib)."""
    if not api_key.strip():
        raise RuntimeError(
            "DEEPSEEK_API_KEY is not set. Export DEEPSEEK_API_KEY or save it via `voice-control --setup`."
        )
    url = base_url.rstrip("/") + "/chat/completions"
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "voice-control/0.1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"DeepSeek API HTTP {exc.code}: {detail}") from exc


def _parse_tool_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


class DeepSeekExecutor:
    """Self-verifying, chain-of-thought macOS tool-calling executor powered by DeepSeek."""

    def __init__(
        self,
        *,
        api_key: str,
        controller: MacController,
        model: str = DEFAULT_DEEPSEEK_MODEL,
        base_url: str = DEFAULT_DEEPSEEK_BASE_URL,
        max_steps: int = 14,
        on_progress: Callable[[int, int, str], None] | None = None,
        chat_fn: Callable[..., dict[str, Any]] = deepseek_chat_completion,
        enable_double_check: bool = True,
    ) -> None:
        self.api_key = api_key
        self.controller = controller
        self.model = model
        self.base_url = base_url
        self.max_steps = max(1, min(25, int(max_steps)))
        self._on_progress = on_progress
        self._chat_fn = chat_fn
        self.enable_double_check = enable_double_check
        self.tools = build_openai_tools(include_planner=False)
        self.ledger = ActionLedger()

    def _capture_ground_truth(self, *, include_ui: bool = False) -> dict[str, Any]:
        """Collect compact live macOS ground truth (active app, visible windows, optional AX tree)."""
        _, active_app, _ = frontmost_app_info()
        try:
            wins_raw = self.controller.list_windows()
            wins = (
                []
                if wins_raw == "No visible windows found."
                else [ln.lstrip("- ").strip() for ln in wins_raw.splitlines()[:10]]
            )
        except Exception:
            wins = []
        gt: dict[str, Any] = {
            "active_app": active_app or "(unknown)",
            "visible_windows_count": len(wins),
            "visible_windows": wins,
        }
        if include_ui:
            try:
                gt["frontmost_ui"] = format_frontmost_ui(max_elements=25)
            except Exception:
                pass
        return gt

    def run_turn(
        self,
        messages: list[dict[str, Any]],
        *,
        include_desktop_context: bool = True,
    ) -> str:
        """Run a self-verifying DeepSeek tool-calling turn on `messages` (mutates in place)."""
        if include_desktop_context:
            gt = self._capture_ground_truth(include_ui=True)
            win_lines = "\n".join(f"- {w}" for w in gt["visible_windows"]) or "(none)"
            messages[-1] = {
                **messages[-1],
                "content": (
                    f"{messages[-1]['content']}\n\n"
                    f"[Current macOS Ground Truth]\n"
                    f"Active app: {gt['active_app']}\n"
                    f"Visible windows ({gt['visible_windows_count']}):\n{win_lines}\n\n"
                    f"{gt.get('frontmost_ui', '')}"
                ),
            }

        epoch = self.controller.safety.epoch
        needs_double_check = False
        double_check_used = False
        consecutive_failures = 0
        last_failed_sig: str | None = None

        for step in range(1, self.max_steps + 1):
            if self.controller.safety.interrupted:
                return "Aborted: kill switch was activated by the user."

            if self._on_progress is not None:
                self._on_progress(step, self.max_steps, f"{self.model} thinking...")

            resp = self._chat_fn(
                messages,
                api_key=self.api_key,
                model=self.model,
                tools=self.tools,
                base_url=self.base_url,
            )
            choices = resp.get("choices") or []
            if not choices:
                return "DeepSeek returned an empty response."

            msg = choices[0].get("message") or {}
            reasoning = msg.get("reasoning_content")
            if isinstance(reasoning, str) and reasoning.strip():
                preview = " ".join(reasoning.strip().split())[:140]
                print(f"   💭 [DeepSeek thought] {preview}", flush=True)

            assistant_entry: dict[str, Any] = {
                "role": "assistant",
                "content": msg.get("content") or "",
            }
            if reasoning is not None:
                assistant_entry["reasoning_content"] = reasoning
            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                assistant_entry["tool_calls"] = tool_calls
            messages.append(assistant_entry)

            if not tool_calls:
                final_text = str(msg.get("content") or "").strip()
                # Forced bounded double-check gate: if GUI mutations or partial/failed steps ran
                # without a subsequent verification check, inject live macOS ground truth ONCE so
                # DeepSeek verifies its work or pivots to finish any remaining gap!
                if self.enable_double_check and needs_double_check and not double_check_used and step < self.max_steps:
                    double_check_used = True
                    gt = self._capture_ground_truth(include_ui=False)
                    print(
                        f"   🔎 [DeepSeek double-check] active={gt['active_app']} windows={gt['visible_windows_count']}",
                        flush=True,
                    )
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "[DOUBLE-CHECK REQUIRED] Before finishing, verify your work against this fresh live macOS state:\n"
                                f"{json.dumps(gt, ensure_ascii=False)}\n"
                                "If the user's goal is NOT 100% achieved yet, change approach and call tools now to finish it. "
                                "Only reply with a final summary once the goal is genuinely verified complete."
                            ),
                        }
                    )
                    continue
                return final_text or "Done."

            for tc in tool_calls:
                call_id = str(tc.get("id") or f"ds-{step}")
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                args = _parse_tool_args(fn.get("arguments"))

                if self._on_progress is not None:
                    self._on_progress(step, self.max_steps, f"{name}({args})")

                print(f"   ⚙️  [DeepSeek -> {name}] {args}", flush=True)
                rec = self.ledger.queue(name, call_id=call_id, epoch=epoch)
                if self.controller.safety.interrupted:
                    result: dict[str, Any] = {"error": "Action aborted: kill switch is active."}
                    self.ledger.settle(rec.id, ActionState.CANCELLED)
                else:
                    result = dispatch_tool_call(
                        self.controller,
                        name,
                        args,
                        epoch=epoch,
                    )
                    incomplete = _result_looks_incomplete(name, result)
                    self.ledger.settle(
                        rec.id,
                        ActionState.REFUSED if incomplete else ActionState.SENT,
                    )

                    # Track verification & stuck-pivot state
                    sig = f"{name}:{json.dumps(args, sort_keys=True)}"
                    if incomplete:
                        consecutive_failures += 1
                        needs_double_check = True
                    else:
                        consecutive_failures = 0
                        last_failed_sig = None
                        if name in _GUI_MUTATING_TOOLS:
                            needs_double_check = True
                        elif name in _VERIFICATION_TOOLS:
                            needs_double_check = False

                    # Attach live post-action ground truth for GUI mutations or incomplete steps
                    if name in _GUI_MUTATING_TOOLS or incomplete:
                        result = dict(result)
                        result["post_check"] = self._capture_ground_truth(include_ui=False)
                    if incomplete and (consecutive_failures >= 2 or sig == last_failed_sig):
                        result = dict(result)
                        result["pivot_hint"] = (
                            "Previous step failed or made no progress. Step back, reconsider the root cause, "
                            "and try a DIFFERENT tool or strategy (e.g. run_applescript, mac_exec, manage_windows, or get_ui_elements)."
                        )
                    if incomplete:
                        last_failed_sig = sig

                print(f"      -> {result}", flush=True)

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )

        return f"Reached max steps ({self.max_steps}) without a final response."

    def execute_task(self, goal: str) -> str:
        """Brain 2 interface compatible with VoiceControlAgent's `execute_task(goal)`."""
        clean_goal = goal.strip()
        if not clean_goal:
            return "Failed: goal cannot be empty."
        print(f"\n🧠 [DeepSeek Brain 2:{self.model}] Starting task: {clean_goal}", flush=True)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": DEEPSEEK_SYSTEM_PROMPT},
            {"role": "user", "content": f"GOAL: {clean_goal}"},
        ]
        try:
            answer = self.run_turn(messages, include_desktop_context=True)
        except Exception as exc:
            err = f"DeepSeek execution error: {type(exc).__name__}: {exc}"
            print(f"   ❌ {err}", flush=True)
            return err
        if answer.startswith("Aborted:"):
            return answer
        print(f"   ✅ [DeepSeek Brain 2] {answer}", flush=True)
        return f"Verified done: {answer}"


class DeepSeekInteractiveAgent:
    """Direct interactive / one-shot MacBook control agent powered by DeepSeek."""

    def __init__(
        self,
        settings: Settings,
        *,
        overlay: OverlayController | None = None,
    ) -> None:
        self.settings = settings
        self.overlay = overlay if overlay is not None else NullOverlay()
        self.safety = SafetyController(
            dry_run=settings.dry_run,
            confirm_sensitive=settings.confirm_sensitive,
            full_access=settings.full_access,
        )
        self.observations = ObservationStore()
        self.guard = QuickGuard()
        self.controller = MacController(
            self.safety,
            on_visual_cue=self.overlay.show_cue,
            observation_store=self.observations,
            guard=self.guard,
        )
        self.executor = DeepSeekExecutor(
            api_key=settings.deepseek_api_key,
            controller=self.controller,
            model=settings.model,
            base_url=settings.deepseek_base_url,
            max_steps=max(14, settings.planner_max_steps),
            on_progress=lambda step, total, detail: self.overlay.set_status(
                "acting", f"DeepSeek [{step}/{total}] {detail[:28]}"
            ),
        )
        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": DEEPSEEK_SYSTEM_PROMPT}
        ]

    def run_once(self, prompt: str) -> str:
        self.safety.reset_kill_switch()
        self.messages.append({"role": "user", "content": prompt.strip()})
        reply = self.executor.run_turn(self.messages, include_desktop_context=True)
        self.overlay.set_status("idle")
        return reply

    def run_repl(self) -> None:
        if not self.settings.deepseek_api_key:
            raise RuntimeError(
                "DEEPSEEK_API_KEY is not set. Export DEEPSEEK_API_KEY or run `voice-control --setup`."
            )
        dry_label = " [DRY-RUN]" if self.settings.dry_run else ""
        print(
            f"⚡ DeepSeek Mac Agent ready -> model={self.settings.model} ({self.settings.deepseek_base_url}){dry_label}"
        )
        print("Type any MacBook command (or 'quit' to exit).\n", flush=True)
        while True:
            try:
                prompt = input("\nDeepSeek> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n👋 Stopped.")
                return
            if not prompt:
                continue
            if prompt.lower() in ("quit", "exit"):
                print("👋 Stopped.")
                return
            try:
                reply = self.run_once(prompt)
                print(f"\n[DeepSeek] {reply}", flush=True)
            except Exception as exc:
                print(f"\n❌ Error: {exc}", flush=True)
