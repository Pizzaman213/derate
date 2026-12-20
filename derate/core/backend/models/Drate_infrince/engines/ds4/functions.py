"""What ds4 can do on one Spark, and every setting its server has.

`tests/ds4_models.py --check` holds this to the image's own `--help all`: a
flag no entry names fails it, so a newer ds4 cannot add one unnoticed.
"""

from __future__ import annotations

from ..functions import NOT_OFFERED, OFF, ON, REFUSED, WORKS, Choice, EngineFunction

_SWITCH = lambda *args: (Choice(OFF, "Off"), Choice(ON, "On", args))  # noqa: E731
_MAC = "Works on a Mac only."
_TUNING = "A fine-tuning setting. derate leaves it at ds4's own value, and nobody has measured another."
_DERATE = "derate sets it."

FUNCTIONS: tuple[EngineFunction, ...] = (
    EngineFunction("chat", WORKS),
    EngineFunction("streaming", WORKS),
    EngineFunction("usage", WORKS),
    EngineFunction("tools", WORKS),
    EngineFunction("thinking", WORKS, why="Each request chooses, with think or reasoning_effort."),
    EngineFunction("stop", WORKS),
    EngineFunction("key", WORKS),
    EngineFunction("too_long", WORKS, flags=("--ctx",), why="Set by Context."),
    EngineFunction("concurrency", WORKS, flags=("--batched-session",), why="Set by Requests at once."),
    EngineFunction("prompt_reuse", WORKS, why="One chat per user is kept in memory."),
    # What the operator picks, in the order the screen shows it.
    EngineFunction(
        "drafting", WORKS, flags=("--mtp", "--mtp-model", "--dspark"), one_user=True, automatic=True,
        why="ds4 guesses a few words ahead with a small model and checks them.",
        choices=_SWITCH("--mtp")),
    EngineFunction(
        "exact_sampling", WORKS, "Keep normal randomness", flags=("--mtp-exact-sampling",), needs="drafting",
        why="Without it, replies while drafting vary a little less than they normally would.",
        choices=_SWITCH("--mtp-exact-sampling")),
    EngineFunction("images", WORKS, flags=("--vision",), why="PNG and JPEG sent inside the request.",
                   choices=_SWITCH("--vision", "{file}")),
    EngineFunction(
        "saved_chats", WORKS, flags=("--kv-disk-dir", "--kv-disk-space-mb"),
        why="Going back to an earlier chat does not read it all again. It writes chat text to this machine's disk, where it stays until the model is deleted.",
        choices=(Choice(OFF, "Off"), *(
            Choice(str(gb), f"{gb} GB", ("--kv-disk-dir", "{dir}", "--kv-disk-space-mb", str(gb * 1024)))
            for gb in (4, 8, 16)))),
    EngineFunction(
        "expert_cache", WORKS, "In-memory cache",
        flags=("--ssd-streaming", "--ssd-streaming-cache-experts"),
        why="Only for a model read from disk while it answers.",
        choices=(Choice("64", "64 GB"), Choice("80", "80 GB", ("--ssd-streaming-cache-experts", "80GB")))),
    EngineFunction("exact_math", WORKS, "Exact math", flags=("--quality",),
                   why="Turns off the faster approximate steps.", choices=_SWITCH("--quality")),
    EngineFunction(
        "power", WORKS, "Power limit", flags=("--power",), why="Quieter and cooler, and slower.",
        choices=(Choice("100", "100%"), *(Choice(str(n), f"{n}%", ("--power", str(n))) for n in (80, 60, 40)))),
    EngineFunction(
        "answer_length", WORKS, "Longest answer", flags=("--tokens",),
        why="For a request that names no limit of its own.",
        choices=(Choice("auto", "ds4's own"), *(
            Choice(str(n), f"{n} tokens", ("--tokens", str(n))) for n in (1024, 4096, 16384)))),
    # What cannot be picked, and why.
    EngineFunction(
        "json_schema", REFUSED,
        why="ds4 ignores the schema and answers as it likes, so derate refuses the request. Ask for JSON in the "
            "message, or serve the model on vLLM."),
    EngineFunction("speech", NOT_OFFERED, why="ds4 serves text. Use the tts engine."),
    EngineFunction(
        "warm", NOT_OFFERED, "Load everything at start", flags=("--warm-weights",),
        why="It reads the whole file into memory first, and a launch here then died because the graphics card "
            "could not get its share. It made no answer faster."),
    EngineFunction(
        "two_machines", NOT_OFFERED, "Split over two machines",
        why="ds4 has a mode for it that nobody has run here, and it opens a second port with no login.",
        flags=("--role", "--listen", "--coordinator", "--layers", "--dist-prefill-chunk", "--dist-prefill-window",
               "--dist-activation-bits", "--dist-replay-check", "--debug", "--tensor-parallel",
               "--tensor-parallel-token-prefill", "--transport", "--rdma-device", "--rdma-gid-index", "--debug-hash")),
    EngineFunction("two_cards", NOT_OFFERED, "Several graphics cards", why="A DGX Spark has one.",
                   flags=("--gpu-vram", "--gpu-devices", "--cuda-tensor-parallel")),
    EngineFunction("ngrams_in_ram", NOT_OFFERED, "Word tables in memory", flags=("--ngrams-in-ram",),
                   why="They are 95 GiB, which does not fit beside the model on a DGX Spark."),
    EngineFunction("steering", NOT_OFFERED, "Steering file",
                   flags=("--dir-steering-file", "--dir-steering-ffn", "--dir-steering-attn"),
                   why="It needs a file made for one model, and derate has no way to take one yet."),
    EngineFunction("trace", NOT_OFFERED, "Trace file", flags=("--trace",),
                   why="It writes every prompt and answer to a file."),
    EngineFunction("cors", NOT_OFFERED, "Calls from a web page", flags=("--cors",),
                   why="Web pages call derate, not the engine."),
    EngineFunction("pinned_layers", NOT_OFFERED, "Layers kept in memory", flags=("--ssd-streaming-full-layers",),
                   why=_MAC),
    EngineFunction(
        "draft_tuning", NOT_OFFERED, "Draft tuning", why=_TUNING,
        flags=("--mtp-draft", "--mtp-margin", "--mtp-timing", "--dspark-confidence", "--dspark-strict")),
    EngineFunction(
        "cache_tuning", NOT_OFFERED, "Cache tuning", why=_TUNING,
        flags=("--ssd-streaming-cold", "--ssd-streaming-preload-experts")),
    EngineFunction("prompt_tuning", NOT_OFFERED, "Prompt reading in steps", why=_TUNING,
                   flags=("--prefill-chunk", "--mixed-prefill-quantum", "--threads")),
    EngineFunction(
        "saved_chat_tuning", NOT_OFFERED, "Saved-chat tuning", why=_TUNING,
        flags=("--kv-cache-min-tokens", "--kv-cache-cold-max-tokens", "--kv-cache-continued-interval-tokens",
               "--kv-cache-boundary-trim-tokens", "--kv-cache-boundary-align-tokens",
               "--kv-cache-reject-different-quant", "--disable-exact-dsml-tool-replay", "--tool-memory-max-ids")),
    EngineFunction("test_memory", NOT_OFFERED, "Pretend to have less memory", flags=("--simulate-used-memory",),
                   why="A setting for testing ds4 itself."),
    EngineFunction(
        "basics", NOT_OFFERED, "Model, address and backend", why=_DERATE,
        flags=("--model", "--served-model-name", "--host", "--port", "--chdir", "--backend", "--cuda", "--cpu",
               "--metal", "--rocm", "--help", "--version")),
)
