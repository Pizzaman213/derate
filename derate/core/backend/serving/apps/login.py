"""A generated dashboard login: who derate signs an app's page in as, and
whether a recreate may hand the app a new password."""
from __future__ import annotations

import secrets

from .spec import AppSpec

LOGIN_USER = "derate"
Login = tuple[str, str]


def new_login() -> Login:
    return (LOGIN_USER, secrets.token_urlsafe(18))


def login_answer(login: Login | None) -> dict | None:
    return {"user": login[0], "password_once": login[1]} if login else None


def login_for_change(spec: AppSpec, current: Login | None, *, new_password: bool) -> tuple[Login | None, bool]:
    """The login a recreate hands the container, and whether it is a new
    password to show once. *current* is what the running container holds
    (None when it could not be read). An app with ``login.reset: false``
    reads its login only at first start: the account lives in its volume,
    so it is handed whatever it had and never a new one -- a password shown
    here would not be the one it accepts."""
    if not spec.has_login:
        return None, False
    if not spec.login_reset:
        return current, False
    if new_password or current is None:
        return new_login(), True
    return current, False
