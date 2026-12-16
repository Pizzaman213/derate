"""What SGLang can do here."""

from __future__ import annotations

from ..functions import NOT_OFFERED, REFUSED, WORKS, EngineFunction

FUNCTIONS: tuple[EngineFunction, ...] = (
    EngineFunction("chat", WORKS),
    EngineFunction("streaming", WORKS),
    EngineFunction("usage", WORKS),
    EngineFunction("tools", WORKS, why="set by the tool-call parser.", flags=("--tool-call-parser",)),
    EngineFunction("thinking", WORKS, why="each request chooses, with chat_template_kwargs."),
    EngineFunction("stop", WORKS),
    EngineFunction("json_schema", WORKS),
    EngineFunction(
        "images", NOT_OFFERED,
        why="on the image derate runs, Qwen's picture models either do not start or call every picture white. "
            "Use vLLM for pictures."),
    EngineFunction("drafting", REFUSED, why="derate can ask SGLang for it only with Qwen4 and its DFlash draft. Use vLLM for other models."),
    EngineFunction("concurrency", WORKS, why="set by Sequences.", flags=("--max-running-requests",)),
    EngineFunction("prompt_reuse", WORKS, why="always on."),
    EngineFunction("saved_chats", NOT_OFFERED, why="it needs a storage service derate does not run."),
    EngineFunction("key", WORKS),
    EngineFunction("too_long", WORKS, why="set by Context.", flags=("--context-length",)),
    EngineFunction("speech", NOT_OFFERED, why="use the tts engine."),
)
