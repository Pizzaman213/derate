"""Whether a served model can run an app, said as a sentence.

Asked against the gateway's own routing index, so the answer is about what
`/v1` serves this second, not about what is configured. Only what the
manifest declares under ``needs`` is checked, and only what derate can see:

* **context** -- ``context_length`` is what `/v1/models` advertises. A name
  with none advertised is allowed with a note, because refusing for want of a
  number would refuse every provider that does not publish one.
* **tools** -- a local deployment can call tools only when it was launched
  with a tool-call parser (``engine_options.tool_call_parser``, rendered as
  ``--enable-auto-tool-choice --tool-call-parser``). An ADOPTED deployment
  never carries its engine options, so derate cannot tell, and the sentence
  says that rather than asserting the parser is missing. A provider model
  answers for itself with ``supports_tools``. One capable target behind a
  name is enough: the router may pick any of them, but each refusal names
  what to change.
* **modality** -- an agent chats; an embedding or speech model is refused.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.contracts.deployment import DeploymentOrigin
from backend.contracts.modality import Modality
from backend.contracts.routing import TargetKind

from .spec import AppSpec


@dataclass(frozen=True)
class ModelFit:
    name: str
    ok: bool
    #: Why it cannot run the app; None when it can.
    reason: str | None
    #: Something true and worth saying that does not block, e.g. "context unknown".
    note: str | None
    context: int | None
    kinds: tuple[str, ...]

    def payload(self) -> dict:
        return {
            "name": self.name,
            "ok": self.ok,
            "reason": self.reason,
            "note": self.note,
            "context": self.context,
            "kinds": list(self.kinds),
        }


def _tool_verdict(spec: AppSpec, name: str, index) -> tuple[str | None, str | None]:
    targets = index.targets.get(name) or []
    local_unknown = False
    for t in targets:
        if t.kind == TargetKind.REMOTE:
            pair = index.remotes.get(t.target_id)
            if pair is not None and pair[1].supports_tools:
                return None, None
        else:
            dep = index.deployments.get(t.target_id)
            if dep is None:
                continue
            if dep.engine_options.tool_call_parser:
                return None, None
            if dep.origin != DeploymentOrigin.LAUNCHED:
                local_unknown = True
    if local_unknown:
        return (
            None,
            f"{name} was adopted rather than launched by derate, so derate cannot tell whether it "
            f"was started with a tool-call parser; {spec.title} needs one.",
        )
    kinds = {t.kind for t in targets}
    if kinds == {TargetKind.REMOTE}:
        return (
            f"{name}'s provider does not list tool calling for it, and {spec.title} calls tools "
            "on every turn. Pick a model that supports tools.",
            None,
        )
    return (
        f"{name} was launched without a tool-call parser, and {spec.title} calls tools on every "
        "turn. Relaunch it with a tool-call parser (Models -> Serve -> Engine options), or pick "
        "another model.",
        None,
    )


def check(spec: AppSpec, name: str, index) -> ModelFit:
    targets = index.targets.get(name) or []
    kinds = tuple(sorted({t.kind.value for t in targets}))
    context = index.context_length.get(name)
    if not targets:
        return ModelFit(
            name, False, f"{name} is not served right now; start it, or pick a model /v1 lists.",
            None, context, kinds,
        )
    modality = index.modality.get(name, Modality.TEXT)
    if modality != Modality.TEXT:
        return ModelFit(
            name, False,
            f"{name} is a {modality.value} model; {spec.title} needs a chat model.",
            None, context, kinds,
        )
    notes: list[str] = []
    if spec.min_context:
        if context is None:
            notes.append(
                f"/v1 does not advertise {name}'s context length; {spec.title} needs at least "
                f"{spec.min_context:,} tokens."
            )
        elif context < spec.min_context:
            return ModelFit(
                name, False,
                f"{name} serves {context:,} tokens of context and {spec.title} needs at least "
                f"{spec.min_context:,}. Relaunch it with a longer context, or pick another model.",
                None, context, kinds,
            )
    if spec.needs_tools:
        reason, note = _tool_verdict(spec, name, index)
        if reason:
            return ModelFit(name, False, reason, None, context, kinds)
        if note:
            notes.append(note)
    return ModelFit(name, True, None, " ".join(notes) or None, context, kinds)


def best(spec: AppSpec, index) -> ModelFit | None:
    """The model an app starts on when nobody picks one: of those that fit, a
    local one before a provider's (it costs nothing per token), then the
    longest context, then by name so the choice is stable. The operator
    changes it inside the app; derate only seeds the first default."""
    fits = [f for f in models_for(spec, index) if f.ok]
    if not fits:
        return None
    return min(fits, key=lambda f: ("local" not in f.kinds, -(f.context or 0), f.name.lower()))


def models_for(spec: AppSpec, index) -> list[ModelFit]:
    """Every name `/v1` serves, fit ones first, each with its verdict."""
    fits = [check(spec, name, index) for name in sorted(index.targets)]
    fits = [f for f in fits if index.modality.get(f.name, Modality.TEXT) == Modality.TEXT]
    return sorted(fits, key=lambda f: (not f.ok, f.name.lower()))
