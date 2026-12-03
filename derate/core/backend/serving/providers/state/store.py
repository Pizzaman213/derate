"""Persistence for provider records.

``/data/providers.json`` holds references, never values. The model list is
persisted with each record so a cold start does not depend on the network
being reachable.

Every write is checked against the redactor before it touches disk. A key in
this file would survive a restart, which is the difference between a mistake
and an incident.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict
from pathlib import Path

from backend.contracts.modality import Modality
from backend.contracts.providers import Provider, ProviderKind, ProviderModel
from ..config import (
    KEY_EXPIRY_WARN_DAYS_DEFAULT,
    KEY_EXPIRY_WARN_DAYS_MAX,
    PROVIDERS_FILE,
    data_dir,
)
from ..runtime import DaySpend, ProviderRuntime
from .secrets import Redactor

from backend.core import fsutil, jsonstore

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

#: Kinds an earlier build could store and this one cannot serve, and the
#: sentence the provider's row says instead. A record of one still loads -- as
#: a disabled CUSTOM provider carrying that sentence -- so the list it is in
#: answers and the operator can see it and remove it; removing it is also what
#: deletes the sign-in tokens an old build saved for it.
REMOVED_KINDS = {
    "claude_code": (
        "the Anthropic plan (unofficial) sign-in was removed from derate; "
        "remove this provider, and add Anthropic models through an OpenRouter "
        "provider instead"
    ),
}


def _model_to_dict(model: ProviderModel) -> dict:
    return asdict(model)


def _model_from_dict(raw: dict) -> ProviderModel:
    return ProviderModel(
        served_name=str(raw.get("served_name", "")),
        upstream_id=str(raw.get("upstream_id", "")),
        context_length=int(raw.get("context_length") or 0),
        supports_streaming=bool(raw.get("supports_streaming", True)),
        supports_tools=bool(raw.get("supports_tools", False)),
        input_cost_per_mtok=_opt_float(raw.get("input_cost_per_mtok")),
        output_cost_per_mtok=_opt_float(raw.get("output_cost_per_mtok")),
        modality=_modality(raw.get("modality")),
        price_per_minute_usd=_opt_float(raw.get("price_per_minute_usd")),
    )


def _modality(value: object) -> Modality:
    """The persisted modality, or TEXT when the record predates it.

    ``_model_to_dict`` has always written this field and this function has
    always dropped it, so every provider model came back from disk as TEXT and
    a restart put ``whisper-1`` in the chat picker as an ordinary chat model --
    the exact defect the modality field was added to close. An unrecognized
    value falls back rather than raising: a catalogue is cached state, and one
    unknown word in it is not a reason to lose the whole file.
    """
    if isinstance(value, Modality):
        return value
    try:
        return Modality(value)
    except ValueError:
        return Modality.TEXT


def _enabled_models(value: object) -> frozenset[str] | None:
    """The persisted allowlist, or ``None`` for a record written before it.

    A missing key and an explicit ``null`` both mean "this provider was
    configured before the allowlist existed"; it keeps serving its whole
    catalogue rather than going dark on upgrade. Only a list -- including the
    empty one -- means somebody has chosen.
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(str(item) for item in value)
    log.error("ignoring malformed enabled_models (%s); serving whole catalogue", type(value).__name__)
    return None


def _opt_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _pin_prices(value: object) -> dict[str, tuple[float | None, float | None]]:
    """``{upstream_id: [input, output]}`` back as tuples; anything malformed is dropped."""
    out: dict[str, tuple[float | None, float | None]] = {}
    if not isinstance(value, dict):
        return out
    for key, pair in value.items():
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            out[str(key)] = (_opt_float(pair[0]), _opt_float(pair[1]))
    return out


def _warn_days(value: object) -> int:
    """The persisted expiry-warning window, or the default for a record that
    predates it or holds something out of range."""
    if isinstance(value, int) and not isinstance(value, bool) and (
        0 <= value <= KEY_EXPIRY_WARN_DAYS_MAX
    ):
        return value
    return KEY_EXPIRY_WARN_DAYS_DEFAULT


def provider_to_dict(provider: Provider, runtime: ProviderRuntime | None = None) -> dict:
    """The persisted shape. ``api_key_ref`` is a name; there is no key field at all."""
    record = {
        "provider_id": provider.provider_id,
        "kind": ProviderKind(provider.kind).value,
        "display_name": provider.display_name,
        "base_url": provider.base_url,
        "api_key_ref": provider.api_key_ref,
        "enabled": bool(provider.enabled),
        "priority": int(provider.priority),
        "healthy": bool(provider.healthy),
        "last_error": provider.last_error,
        "last_refreshed": float(provider.last_refreshed),
        "models": [_model_to_dict(m) for m in provider.models],
    }
    if runtime is not None:
        record["daily_budget_usd"] = runtime.daily_budget_usd
        record["key_expiry_warn_days"] = runtime.key_expiry_warn_days
        record["aliases"] = dict(runtime.aliases)
        record["backend_pins"] = dict(runtime.backend_pins)
        record["backend_fallbacks"] = dict(runtime.backend_fallbacks)
        record["backend_pin_prices"] = {
            k: [v[0], v[1]] for k, v in runtime.backend_pin_prices.items()
        }
        record["audio_prices"] = dict(runtime.audio_prices)
        # Sorted, so a file two people read side by side does not differ by set
        # iteration order. `null` is not the same as `[]` here and is written as
        # itself: see ProviderRuntime.enabled_models for why the two must stay
        # distinguishable across a restart.
        record["enabled_models"] = (
            None if runtime.enabled_models is None else sorted(runtime.enabled_models)
        )
        record["spend"] = {day: asdict(s) for day, s in runtime.spend.items()}
    return record


def provider_from_dict(raw: dict) -> tuple[Provider, ProviderRuntime]:
    removed = REMOVED_KINDS.get(str(raw.get("kind", "")))
    try:
        kind = ProviderKind(raw.get("kind", "custom"))
    except ValueError:
        kind = ProviderKind.CUSTOM
    provider = Provider(
        provider_id=str(raw["provider_id"]),
        kind=kind,
        display_name=str(raw.get("display_name") or raw["provider_id"]),
        base_url=str(raw.get("base_url", "")),
        api_key_ref=str(raw.get("api_key_ref", "")),
        enabled=bool(raw.get("enabled", True)),
        priority=int(raw.get("priority", 100)),
        models=[_model_from_dict(m) for m in raw.get("models", []) if isinstance(m, dict)],
        healthy=bool(raw.get("healthy", True)),
        last_error=raw.get("last_error"),
        last_refreshed=float(raw.get("last_refreshed") or 0.0),
    )
    # Health and last_error are written to the file for a human reading it,
    # but they are not restored. They describe our last interaction with the
    # upstream, and after a restart there has not been one. Restoring
    # "unhealthy" would leave the provider not admitting, which means no
    # request reaches it, which means nothing ever clears it. The durable
    # condition -- an unresolvable key reference -- is re-derived on load.
    provider.healthy = True
    provider.last_error = None
    runtime = ProviderRuntime(
        provider_id=provider.provider_id,
        healthy=True,
        last_error=None,
        last_refreshed=provider.last_refreshed,
        daily_budget_usd=_opt_float(raw.get("daily_budget_usd")),
        key_expiry_warn_days=_warn_days(raw.get("key_expiry_warn_days")),
        aliases={str(k): str(v) for k, v in (raw.get("aliases") or {}).items()},
        enabled_models=_enabled_models(raw.get("enabled_models")),
        backend_pins={str(k): str(v) for k, v in (raw.get("backend_pins") or {}).items()},
        backend_fallbacks={
            str(k): bool(v) for k, v in (raw.get("backend_fallbacks") or {}).items()
        },
        backend_pin_prices=_pin_prices(raw.get("backend_pin_prices")),
        audio_prices={
            str(k): float(v)
            for k, v in (raw.get("audio_prices") or {}).items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v) and v >= 0
        },
    )
    for day, spend in (raw.get("spend") or {}).items():
        if isinstance(spend, dict):
            runtime.spend[str(day)] = DaySpend(
                usd=float(spend.get("usd") or 0.0),
                input_tokens=int(spend.get("input_tokens") or 0),
                output_tokens=int(spend.get("output_tokens") or 0),
                requests=int(spend.get("requests") or 0),
                unpriced_requests=int(spend.get("unpriced_requests") or 0),
                # Absent in every record written before metering existed. Zero
                # is the right read there: those days were priced from the rate
                # card, which is exactly what a zero here means.
                metered_requests=int(spend.get("metered_requests") or 0),
            )
    if removed is not None:
        # Never routed again: disabled, and unhealthy with the reason, which is
        # what the providers screen shows on the row.
        provider.enabled = False
        provider.healthy = runtime.healthy = False
        provider.last_error = runtime.last_error = removed
    return provider, runtime


class ProviderStore:
    """Reads and writes ``providers.json``. Atomic, and never with a key in it."""

    def __init__(self, path: Path | None = None, *, redactor: Redactor | None = None) -> None:
        self.path = Path(path) if path is not None else data_dir() / PROVIDERS_FILE
        self.redactor = redactor or Redactor()

    def load(self) -> list[tuple[Provider, ProviderRuntime]]:
        """Load persisted providers. A corrupt file is not a reason to fail startup.

        It is kept as ``providers.json.corrupt-<ts>`` and the gateway starts with
        none, so the next save cannot overwrite the only copy. A file from a
        newer build is :class:`~backend.core.jsonstore.StoreTooNew`.
        """
        raw = jsonstore.load_object(self.path, newest=SCHEMA_VERSION, allow_list=True)
        if raw is None:
            return []
        # The first format was a bare list of records; it still reads.
        records = raw if isinstance(raw, list) else (raw.get("providers") or [])
        if not isinstance(records, list):
            jsonstore.quarantine(self.path, "its providers field is not a list")
            return []
        loaded: list[tuple[Provider, ProviderRuntime]] = []
        for record in records:
            if not isinstance(record, dict) or "provider_id" not in record:
                continue
            try:
                loaded.append(provider_from_dict(record))
            except (KeyError, TypeError, ValueError) as exc:
                log.error("skipping malformed provider record: %s", type(exc).__name__)
        return loaded

    def save(self, entries: list[tuple[Provider, ProviderRuntime]]) -> None:
        payload = {
            "version": SCHEMA_VERSION,
            "providers": [provider_to_dict(p, r) for p, r in entries],
        }
        text = json.dumps(payload, indent=2, sort_keys=True)
        # The guarantee, enforced rather than assumed.
        self.redactor.assert_clean(text, f"persisted record {self.path}")
        fsutil.write_private_atomic(self.path, text)
