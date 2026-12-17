"""What an engine can do, said once, and what a launch was told to turn on.

Every engine answers for every name in `REQUIRED`: it works (and
`proofs.json` beside the engine says when that was seen), derate refuses it,
or it is not offered. The last two carry the reason the screen shows. Nothing
is left blank, so an engine cannot be added with a hole nobody mentions
(tests/unit/test_engine_requirements.py).

A function with `choices` is one the operator picks on the model page. On an
engine with a proved list it can be picked only where somebody measured that
file with it (`ProvedModel.functions`): the gate charges what it added.

`render.serve_argv` puts every choice on the command line, so an engine only
lists them. Standard library only, like `spec.py`, which imports this.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from .spec import EngineSpec, ProvedModel

WORKS, REFUSED, NOT_OFFERED = "works", "refused", "not_offered"
OFF, ON = "off", "on"
#: On, by derate's own pick. Kept apart from a choice, so a relaunch (a crash, a
#: boot, "Roll back to this") picks again for the memory there is then.
AUTO = "auto"

#: The functions an engine is asked about, and what the screen calls them.
REQUIRED: dict[str, str] = {
    "chat": "Chat",
    "streaming": "Streamed replies",
    "usage": "Token counts",
    "tools": "Tool calls",
    "thinking": "Thinking on and off",
    "stop": "Stop words",
    "json_schema": "JSON schema",
    "images": "Read images",
    "drafting": "Faster replies (drafting)",
    "concurrency": "More than one user",
    "prompt_reuse": "Follow-ups reuse the chat",
    "saved_chats": "Remember chats on disk",
    "key": "Refuses a wrong key",
    "too_long": "Refuses a prompt that is too long",
    "speech": "Speech",
}


@dataclass(frozen=True)
class Choice:
    """One value of a function. *args* may hold `{file}` (the function's own
    file, where the container sees it) and `{dir}` (a folder that outlives it)."""

    value: str
    label: str
    args: tuple[str, ...] = ()


@dataclass(frozen=True)
class EngineFunction:
    id: str
    state: str
    label: str = ""
    #: Why it cannot be used; for one that works, what it costs the operator.
    why: str = ""
    #: The engine's own flags this entry answers for.
    flags: tuple[str, ...] = ()
    #: What the operator picks between, the engine's own default first. Empty
    #: for one that is simply on, or set by another control.
    choices: tuple[Choice, ...] = ()
    #: Another function that has to be on.
    needs: str = ""
    #: It works for one user at a time.
    one_user: bool = False
    #: Left unsaid, derate turns it on where it can only help (`automatic`).
    automatic: bool = False

    @property
    def name(self) -> str:
        return self.label or REQUIRED[self.id]

    def choice(self, value: str) -> Choice | None:
        return next((c for c in self.choices if c.value == value), None)


@dataclass(frozen=True)
class ExtraFile:
    """A file a function loads beside the model's own."""

    repo: str
    file: str
    revision: str
    bytes: int


@dataclass(frozen=True)
class ProvedFunction:
    """One function measured with one file. *extra* is the most memory each
    value added to a launch without it."""

    id: str
    extra: tuple[tuple[str, int], ...] = ()
    #: Replaces the engine's own args for this file, by value.
    args: tuple[tuple[str, tuple[str, ...]], ...] = ()
    file: ExtraFile | None = None
    #: (what was asked for, tok/s without it, tok/s with it).
    speeds: tuple[tuple[str, float, float], ...] = ()
    #: Tok/s reading a prompt of 6,000 to 7,400 tokens, without it and with it.
    reads: tuple[float, float] | None = None
    #: (another function, why the engine does not do both with this file).
    not_with: tuple[tuple[str, str], ...] = ()
    #: Set when this file cannot use it, in place of everything above.
    why_not: str = ""

    @property
    def faster(self) -> bool:
        """Every prompt measured came back faster with it."""
        return bool(self.speeds) and all(on > off for _, off, on in self.speeds)


Chosen = Iterable[tuple[str, str]]


def on(spec: "EngineSpec", chosen: Chosen) -> list[tuple[EngineFunction, str]]:
    """The functions set away from the engine's default, in the spec's order."""
    picked = {name: ON if value == AUTO else value for name, value in dict(chosen).items()}
    return [(f, picked[f.id]) for f in spec.functions
            if f.id in picked and f.choices and picked[f.id] != f.choices[0].value]


def said(chosen: Chosen) -> dict[str, str]:
    """*chosen* without what derate picked."""
    return {name: value for name, value in dict(chosen).items() if value != AUTO}


def with_needed(spec: "EngineSpec", chosen: Chosen) -> dict[str, str]:
    """*chosen* less what derate picks by itself, plus what one of them needs on
    that nobody spoke of. Said to be off, it stays off, and `refusal` answers;
    so does it to an `AUTO` for what derate never picks."""
    ours = {f.id for f in spec.functions if f.automatic}
    picked = {name: value for name, value in dict(chosen).items() if value != AUTO or name not in ours}
    for f, _ in on(spec, picked.items()):
        if f.needs:
            picked.setdefault(f.needs, AUTO)
    return picked


def one_user(spec: "EngineSpec", chosen: Chosen) -> bool:
    """Whether something in *chosen* works for one user at a time."""
    return any(f.one_user for f, _ in on(spec, chosen))


def refusal(spec: "EngineSpec", model_id: str | None, chosen: Chosen, sessions: int | None = None) -> str | None:
    """Why a launch of *model_id* cannot have *chosen*, or None. *model_id* or
    *sessions* None leaves out what depends on it."""
    known = {f.id: f for f in spec.functions}
    for name, value in dict(chosen).items():
        f = known.get(name)
        if f is None:
            return f"{spec.name} has no function {name!r}. It has: {', '.join(sorted(known)) or 'none'}."
        if f.state != WORKS:
            return f"{f.name} cannot be turned on for {spec.name}: {f.why}"
        if not f.choices:
            return f"{f.name} is not something a {spec.name} launch is told: {f.why or 'It is always on.'}"
        if f.choice(value) is None and not (value == AUTO and f.automatic):
            return f"{f.name} takes {', '.join(c.value for c in f.choices)}, not {value!r}."
    model = spec.proved_model(model_id) if model_id is not None else None
    active = on(spec, chosen)
    for f, value in active:
        if f.needs and f.needs not in {g.id for g, _ in active}:
            return f"{f.name} needs {known[f.needs].name} on as well."
        if f.one_user and sessions is not None and sessions > 1:
            return f"{f.name} works for one user at a time on {spec.name}. Set the users to 1, or turn it off."
        if spec.proved is not None and model_id is not None:
            proved = model.function(f.id) if model else None
            if proved is None or proved.why_not or value not in dict(proved.extra):
                why = proved.why_not if proved and proved.why_not else "Nobody has measured it with this file."
                return f"{f.name} cannot be turned on for this model on {spec.name}: {why}"
            for other, why in proved.not_with:
                if other in {g.id for g, _ in active}:
                    return f"{f.name} and {known[other].name} cannot both be on for this model: {why}"
    return None


def extra_bytes(spec: "EngineSpec", model_id: str, chosen: Chosen) -> int:
    """What *chosen* was measured to add to a launch of *model_id*."""
    model = spec.proved_model(model_id)
    found = ((model.function(f.id), value) for f, value in on(spec, chosen)) if model else ()
    return sum(dict(p.extra).get(value, 0) for p, value in found if p)


def files(spec: "EngineSpec", model_id: str, chosen: Chosen) -> list[tuple[str, ExtraFile]]:
    """(function, file) for everything *chosen* loads beside the model."""
    model = spec.proved_model(model_id)
    found = (model.function(f.id) for f, _ in on(spec, chosen)) if model else ()
    return [(p.id, p.file) for p in found if p and p.file]


def args(
    spec: "EngineSpec", model_id: str, chosen: Chosen, *, paths: Mapping[str, str], folder: str,
) -> list[str]:
    """The flags *chosen* adds, with *paths* (function -> its file in the
    container) and *folder* filled in."""
    model = spec.proved_model(model_id)
    out: list[str] = []
    for f, value in on(spec, chosen):
        proved = model.function(f.id) if model else None
        template = dict(proved.args).get(value) if proved else None
        for token in template or f.choice(value).args:
            if token == "{file}" and f.id not in paths:
                raise ValueError(f"{f.name} needs a file, and nothing says where it is in the container")
            out.append({"{file}": paths.get(f.id, ""), "{dir}": folder}.get(token, token))
    return out


def merge(base: Iterable[str], added: Iterable[str]) -> list[str]:
    """*base* with *added* after it; a flag both name keeps *added*'s value.
    Every flag here takes one value or none."""
    def pairs(tokens: Iterable[str]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        flag = ""
        for token in tokens:
            if token.startswith("--"):
                flag = token
                out[flag] = [token]
            else:
                out[flag].append(token)
        return out

    return [t for group in {**pairs(base), **pairs(added)}.values() for t in group]


def automatic(spec: "EngineSpec", model_id: str, chosen: Chosen, *, sessions: int, room: int) -> dict[str, str]:
    """*chosen*, plus each `automatic` function nobody spoke of, where every
    prompt was measured faster with it and *room* bytes are left over for it."""
    picked, model = dict(chosen), spec.proved_model(model_id)
    active = {f.id for f, _ in on(spec, picked.items())}
    for f in spec.functions:
        proved = model.function(f.id) if model else None
        if not f.automatic or f.id in picked or proved is None or not proved.faster or f.one_user and sessions > 1:
            continue
        if active & set(dict(proved.not_with)):
            continue
        needs = dict(proved.extra).get(ON, 0)
        if needs <= room:
            picked[f.id], room = AUTO, room - needs
    return picked


def wants_schema(body: Mapping) -> bool:
    """Whether a request asks for an answer held to a form, in any spelling an
    engine here reads. An empty one asks for nothing."""
    asked = body.get("response_format")
    if isinstance(asked, Mapping):
        asked = asked.get("type") or ("no type" if asked else None)
    elif asked not in ("json", "json_object", "json_schema"):
        asked = None  # speech and transcription name a file format here
    return asked not in (None, "text") or any(
        body.get(name) not in (None, "", False, [])
        for name in ("structured_outputs", "guided_json", "guided_regex", "guided_choice", "guided_grammar", "json_schema", "grammar",
                     "regex", "ebnf", "structural_tag"))


def request_refusal(spec: "EngineSpec", body: Mapping) -> str | None:
    """Why *spec*'s engine cannot answer *body* as asked: something it would
    ignore without saying so."""
    f = next((f for f in spec.functions if f.id == "json_schema" and f.state != WORKS), None)
    return f"This model is served by {spec.name}. {f.name}: {f.why}" if f and wants_schema(body) else None


def model_rows(model: "ProvedModel | None") -> dict[str, dict]:
    """What the screen says about each function with this one file."""
    if model is None:
        return {}
    return {p.id: {"why_not": p.why_not} if p.why_not else {
        "extra_bytes": dict(p.extra),
        "file_bytes": p.file.bytes if p.file else 0,
        "file_repo": p.file.repo if p.file else "",
        "speeds": [{"asked": a, "off": x, "on": y} for a, x, y in p.speeds],
        "reads": {"off": p.reads[0], "on": p.reads[1]} if p.reads else None,
        "faster": p.faster,
        "not_with": dict(p.not_with),
    } for p in model.functions}


def wire(spec: "EngineSpec") -> list[dict]:
    """`/api/runtimes`: the engine's whole list, the same for every model."""
    return [{
        "id": f.id, "label": f.name, "state": f.state, "why": f.why, "flags": list(f.flags),
        "choices": [{"value": c.value, "label": c.label} for c in f.choices],
        "needs": f.needs or None, "one_user": f.one_user, "automatic": f.automatic,
    } for f in spec.functions]
