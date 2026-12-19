# Research Resources

Reference repositories pulled in as shallow git submodules for studying macOS screen capture, cursor/overlay UIs, multimodal computer-use loops, and voice-first desktop assistants.

## Submodules

| Directory | Repo | What to study / borrow |
| --- | --- | --- |
| [`ai-waifu/`](ai-waifu/) | [`joexu22/ai-waifu`](https://github.com/joexu22/ai-waifu) (Farza's **Clicky** / `heyclicky.com`) | Native Swift macOS buddy next to cursor, **ScreenCaptureKit** capture, on-screen pointing/overlay UI (`leanring-buddy/`), streaming voice + Cloudflare Worker proxy (`worker/`). |
| [`self-operating-computer/`](self-operating-computer/) | [`joexu22/self-operating-computer`](https://github.com/joexu22/self-operating-computer) | Multimodal vision-to-action loop, coordinate grounding, OCR/SoM (Set-of-Mark) click accuracy tricks. |
| [`eigent/`](eigent/) | [`joexu22/eigent`](https://github.com/joexu22/eigent) | Open-source Cowork desktop app architecture, multi-agent task orchestration, desktop tool UX. |
| [`py-gpt/`](py-gpt/) | [`joexu22/py-gpt`](https://github.com/joexu22/py-gpt) | Cross-platform Python desktop assistant patterns for voice, vision, MCP, and tool execution. |
| [`ui-tars-desktop/`](ui-tars-desktop/) | [`bytedance/UI-TARS-desktop`](https://github.com/bytedance/UI-TARS-desktop) | Desktop agent architecture and observation/action loops. Archived upstream. |
| [`agent-s/`](agent-s/) | [`simular-ai/Agent-S`](https://github.com/simular-ai/Agent-S) | GUI task planning and execution. |
| [`open-interpreter/`](open-interpreter/) | [`OpenInterpreter/open-interpreter`](https://github.com/OpenInterpreter/open-interpreter) | Local agent execution and computer interaction workflows. |

## Cloning / Updating

If you clone `macos-computer-use-mcp` fresh and want these research repos populated:

```sh
git submodule update --init --depth 1
```
