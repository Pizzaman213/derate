"""What derate's own speech server can do: speech, and nothing a chat needs."""

from __future__ import annotations

from ..functions import NOT_OFFERED, WORKS, EngineFunction

FUNCTIONS: tuple[EngineFunction, ...] = (
    EngineFunction("speech", WORKS),
    EngineFunction("key", WORKS),
    EngineFunction("concurrency", WORKS, why="It makes one at a time, and that many may wait. Set by Requests at once.", flags=("--max-num-seqs",)),
    EngineFunction("streaming", NOT_OFFERED, why="The reply is one whole sound file."),
    EngineFunction("too_long", WORKS, why="Set by Context.", flags=("--max-model-len",)),
    *(EngineFunction(name, NOT_OFFERED, why="This engine makes speech and does not chat.")
      for name in ("chat", "usage", "tools", "thinking", "stop", "json_schema", "images", "drafting",
                   "prompt_reuse", "saved_chats")),
)
