"""The daily spend cap fails CLOSED: a provider whose spend cannot be read is
not $0. Counting it as $0 is how a cap stops tripping -- the remote stays
admitting however much it has spent, and the operator's ceiling is a number
on a screen. ``test_gateway.py`` pins the cap tripping on a readable spend."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.serving.gateway import GatewaySettings, create_app
from tests.unit.test_gateway import SpendingProviders, _remote_chat, build_deps, make_provider


class UnreadableSpend(SpendingProviders):
    def spend_today(self, provider_id):
        raise OSError("spend ledger unreadable")


def _block(settings):
    providers = UnreadableSpend([make_provider()], 0.0)
    app = create_app(build_deps(providers=providers, settings=settings))
    with TestClient(app):
        router = app.state.ctx.router
        router.rebuild(force_scores=True)
        return router._remote_block_reason


def test_an_unreadable_spend_blocks_remotes_while_a_cap_is_set():
    config, reply, backend = _remote_chat(
        UnreadableSpend([make_provider()], 0.0), GatewaySettings(daily_spend_cap_usd=5.0)
    )
    assert config.targets[0].admitting is False
    assert reply.status_code == 503, reply.text
    assert backend.requests == []  # the prompt never left


def test_the_block_says_the_spend_was_unreadable_not_that_it_was_spent():
    assert _block(GatewaySettings(daily_spend_cap_usd=5.0)) == "daily_spend_cap_unreadable"


def test_an_unreadable_spend_with_no_cap_set_blocks_nothing():
    assert _block(GatewaySettings(daily_spend_cap_usd=None)) is None
