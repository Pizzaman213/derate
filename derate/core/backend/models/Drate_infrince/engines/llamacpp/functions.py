"""What llama.cpp can do here, on a machine's processor."""

from __future__ import annotations

from ..functions import NOT_OFFERED, REFUSED, WORKS, EngineFunction

FUNCTIONS: tuple[EngineFunction, ...] = (
    EngineFunction("chat", WORKS),
    EngineFunction("streaming", WORKS),
    EngineFunction("usage", WORKS),
    EngineFunction("tools", WORKS),
    EngineFunction("thinking", WORKS, why="Each request chooses, with chat_template_kwargs."),
    EngineFunction("stop", WORKS),
    EngineFunction("json_schema", WORKS),
    EngineFunction("images", NOT_OFFERED, why="derate does not give llama.cpp the picture file (mmproj) it needs. Use vLLM."),
    EngineFunction("drafting", REFUSED, why="derate has not run llama.cpp with a draft model. Use vLLM."),
    EngineFunction("concurrency", WORKS, why="Set by Requests at once.", flags=("--parallel",)),
    EngineFunction("prompt_reuse", WORKS, why="One chat per user is kept in memory."),
    EngineFunction("saved_chats", NOT_OFFERED, why="llama.cpp saves a chat only when a request asks it to by name, and derate sends none."),
    EngineFunction("key", WORKS),
    EngineFunction("too_long", WORKS, why="Set by Context.", flags=("--ctx-size",)),
    EngineFunction("speech", NOT_OFFERED, why="Use the tts engine."),
)
