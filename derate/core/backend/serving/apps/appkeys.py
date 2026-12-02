"""An app's own derate key: made, renewed, rotated and deleted -- and audited.

Split out of ``manager.py`` because every one of these is a change to a
credential, and every one lands in the audit chain the same way an admin's
change on the Keys screen does (``KeyService`` itself writes no audit rows;
the gateway does for its own routes, and these have none).

Renewal keeps the key id -- a new secret and a new expiry
(``KeyService.renew_key``) -- so an app's usage is one history on the Usage
screen and in its panel. A key deleted by hand is replaced only by
``renewed``, which only an operator's "Renew key now" reaches: the background
pass (``AppManager.rotate_due``) never renews a missing or disabled key,
because deleting or disabling it is how an operator cuts an app off.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from backend.contracts.auth import AuditAction

from .spec import AppSpec

log = logging.getLogger(__name__)

AuditKey = Callable[[str, AuditAction, Any, Any], None]


class AppKeys:
    def __init__(self, keys: Callable[[], Any], audit: AuditKey | None = None) -> None:
        self._keys = keys
        self._audit = audit

    def mint(self, spec: AppSpec, actor: str):
        keys = self._keys()
        minted = keys.create_key(
            name=f"app: {spec.title}",
            org_id=keys.default_org_id(),
            created_by=actor,
            expiry_days=spec.key_expiry_days,
            limits={"rpm": float(spec.key_rpm), "max_concurrent": float(spec.key_max_concurrent)},
            # Every model /v1 serves, now and later: an agent switches models
            # itself, and the operator asked for the whole API.
            allowed_models=None,
            notes=f"Minted for the {spec.title} app on the Apps screen; removed with it.",
        )
        self._audited(actor, AuditAction.KEY_CREATED, None, minted.key)
        return minted

    def renewed(self, spec: AppSpec, key_id: str, actor: str):
        """Same id, new secret, new expiry; a key that is gone is replaced."""
        keys = self._keys()
        before = keys.get_key(key_id)
        if before is None or before.deleted_at is not None:
            log.info("app %s: key %s is gone; minting a new one", spec.id, key_id)
            return self.mint(spec, actor)
        minted = keys.renew_key(key_id, expiry_days=spec.key_expiry_days, actor=actor)
        self._audited(actor, AuditAction.KEY_ROTATED, before, minted.key)
        return minted

    def rotated(self, key_id: str, actor: str):
        """A new secret only (a model or password change recreates the
        container, and the secret it was handed goes with it)."""
        keys = self._keys()
        before = keys.get_key(key_id)
        minted = keys.rotate_key(key_id, actor=actor)
        self._audited(actor, AuditAction.KEY_ROTATED, before, minted.key)
        return minted

    def delete(self, key_id: str, actor: str) -> None:
        keys = self._keys()
        before = keys.get_key(key_id)
        keys.delete_key(key_id, actor=actor)
        if before is not None and before.deleted_at is None:
            self._audited(actor, AuditAction.KEY_DELETED, before, None)

    def _audited(self, actor: str, action: AuditAction, before: Any, after: Any) -> None:
        if self._audit is None:
            return
        try:
            self._audit(actor, action, before, after)
        except Exception:  # noqa: BLE001 -- the change happened; say so loudly
            log.error("app key %s: audit row not written", action.value, exc_info=True)
