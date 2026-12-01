"""The one refusal type every apps module raises.

``gateway/apps_api.py`` turns it into the gateway's ordinary error body
(``errors.error_response``), with ``code`` as the machine-readable code and
``problems`` alongside when a definition failed for several reasons at once.
"""

from __future__ import annotations


class AppError(Exception):
    def __init__(self, code: str, detail: str, status: int = 400, problems: list[str] | None = None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status
        self.problems = problems or []
