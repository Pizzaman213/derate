"""What vLLM can do here. Its own options are typed `EngineOptions` fields, not
choices, so nothing here is picked: each entry says which control sets it."""

from __future__ import annotations

from ..functions import NOT_OFFERED, WORKS, EngineFunction

FUNCTIONS: tuple[EngineFunction, ...] = (
    EngineFunction("chat", WORKS),
    EngineFunction("streaming", WORKS),
    EngineFunction("usage", WORKS),
    EngineFunction("tools", WORKS, why="Set by the tool-call parser.", flags=("--tool-call-parser",)),
    EngineFunction("thinking", WORKS, why="Each request chooses, with chat_template_kwargs."),
    EngineFunction("stop", WORKS),
    EngineFunction("json_schema", WORKS),
    EngineFunction("images", WORKS, why="On a model that takes them."),
    EngineFunction("drafting", WORKS, why="Set by Speculative decoding.", flags=("--speculative-config",)),
    EngineFunction("concurrency", WORKS, why="Set by Requests at once.", flags=("--max-num-seqs",)),
    EngineFunction("prompt_reuse", WORKS, why="Set by Prefix caching.", flags=("--enable-prefix-caching",)),
    EngineFunction("saved_chats", NOT_OFFERED, why="vLLM needs a separate cache service for it. Keeping chats in this "
                   "machine's memory is offered instead, on a machine whose graphics card has its own."),
    EngineFunction("key", WORKS),
    EngineFunction("too_long", WORKS, why="Set by Context.", flags=("--max-model-len",)),
    EngineFunction("speech", NOT_OFFERED, why="Use the tts engine."),
)
