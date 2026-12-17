"""DwarfStar 4 (github.com/antirez/ds4): very large models at 2-bit on one GB10.

Not a general GGUF runner. It loads only the files made for it, so what it
supports is `models.json`, one row per file somebody launched here, and never
an architecture list.

Every flag and line below was read off the commit `docker/ds4.Dockerfile` pins.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..functions import ExtraFile, ProvedFunction
from ..spec import ContainerDefaults, EngineSpec, Markers, ProvedModel, ProvedRun
from .functions import FUNCTIONS

_GIB = 2**30


#: Beside the kinds of answer in models.json: tok/s reading a long prompt.
READING = "reading"
#: Functions measured on top of another: what each was compared with.
_NEEDS = {f.id: f.needs for f in FUNCTIONS if f.needs}


def _function(name: str, row: dict, model: dict) -> ProvedFunction:
    if "why_not" in row:
        return ProvedFunction(name, why_not=row["why_not"])
    file = row.get("file")
    without = model["functions"][_NEEDS[name]]["tps"] if name in _NEEDS else model["speeds"]
    # What a launch with everything on took beyond the sum, kept on one of them.
    together = row.get("together_gib", 0)
    return ProvedFunction(
        name,
        extra=tuple((value, int(round(c["extra_gib"] + together, 1) * _GIB)) for value, c in row["choices"].items()),
        args=tuple((value, tuple(c["args"])) for value, c in row["choices"].items() if "args" in c),
        file=ExtraFile(file["repo"], file["file"], file["revision"], file["bytes"]) if file else None,
        speeds=tuple((asked, without[asked], on) for asked, on in row["tps"].items() if asked != READING),
        reads=(without[READING], row["tps"][READING]) if READING in without and READING in row["tps"] else None,
        not_with=tuple(row.get("not_with", {}).items()),
    )


def _proved() -> tuple[ProvedModel, ...]:
    rows = json.loads((Path(__file__).parent / "models.json").read_text())["models"]
    return tuple(
        ProvedModel(
            model_id=f"{row['repo']}/{row['file']}",
            revision=row["revision"],
            file_bytes=row["bytes"],
            gpu_name=row["gpu_name"],
            runs=tuple(ProvedRun(r["context"], r["sessions"], int(r["peak_gib"] * _GIB)) for r in row["runs"]),
            decode_tps=row["decode_tps"],
            measured_on=row["measured_on"],
            disk_bytes=int(row["disk_gib"] * _GIB),
            args=tuple(row.get("args", ())),
            others_tps=row.get("others_tps", 0),
            functions=tuple(_function(name, f, row) for name, f in row.get("functions", {}).items()),
        )
        for row in rows
    )


#: Off a real `ds4f-q2` launch on spark-26af, 2026-12-15. The port opens only
#: after the model and every session are loaded, so the listening line and a
#: healthy answer arrive together. The fatal lines were produced, not guessed:
#: a missing path, a file that is not a model, and another model's GGUF. Each
#: exits 1 within a second.
MARKERS = Markers(
    loading=(
        "ds4: direct I/O enabled for",
        "aligned repack base:",
        "ds4: CUDA loading model tensors into device cache",
    ),
    starting=(
        "ds4-server: context buffers",
        "ds4-server: listening on http://",
    ),
    fatal=(
        "ds4: cannot open model",
        "ds4: model is not a GGUF file",
        "ds4: required metadata key is missing",
    ),
)

SPEC = EngineSpec(
    name="ds4",
    default_image_env="DERATE_DS4_IMAGE",
    # Built on the Spark by docker/ds4.Dockerfile and tagged there. It is not
    # in the registry.
    default_image="ghcr.io/pizzaman213/derate/ds4:latest",
    expert_parallel_arg=None,
    trust_remote_code_arg=None,
    # `/health`, the key and `--served-model-name` are derate's patch
    # (docker/ds4-server.patch). An unpatched ds4-server exits 2 on the flag.
    health_path="/health",
    api_key_env="DS4_API_KEY",
    # It has a two-machine mode; nothing here has run it.
    shards=False,
    binary=("ds4-server",),
    model_arg="--model",
    # Per session, not a shared pool.
    context_arg="--ctx",
    max_seqs_arg="--batched-session",
    fixed_args=("--cuda",),
    container=ContainerDefaults(shm_size="2g"),
    markers=MARKERS,
    metrics_path=None,
    proved=_proved(),
    # With two, one user's long prompt holds the other's answer to a crawl
    # until it is read: `others_tps` in models.json, where it was measured.
    default_max_seqs=1,
    max_seqs_from_two=True,
    engine_options_supported=frozenset({"env"}),
    functions=FUNCTIONS,
)
