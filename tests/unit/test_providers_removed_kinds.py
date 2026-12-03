"""A provider kind derate no longer ships, still on disk from an older install.

Split out of test_providers.py, which is at its line budget.
"""
import json

from tests.unit.test_providers import add_openrouter, make_service


def test_a_stored_record_of_a_removed_kind_is_its_own_row_and_never_routed(tmp_path):
    """``claude_code`` (the unofficial Claude subscription sign-in) was removed.

    An install that had one keeps the record in providers.json. Loading it
    must not drop the file's other providers, must not fail any list, and must
    not route a request to it: it comes back disabled, saying why.
    """
    from fastapi.testclient import TestClient

    from backend.serving.gateway import create_app
    from tests.unit.test_gateway import build_deps
    from backend.serving.providers.state.store import REMOVED_KINDS

    service = make_service(tmp_path)
    add_openrouter(service)
    raw = json.loads((tmp_path / "providers.json").read_text())
    raw["providers"].append({
        "provider_id": "claude_code", "kind": "claude_code",
        "display_name": "Anthropic plan (unofficial)",
        "base_url": "https://api.anthropic.com/v1", "api_key_ref": "",
        "enabled": True, "priority": 100,
        "models": [{"served_name": "claude-x", "upstream_id": "claude-x",
                    "context_length": 1000, "supports_streaming": True,
                    "supports_tools": True, "input_cost_per_mtok": None,
                    "output_cost_per_mtok": None}],
        "enabled_models": None,
    })
    (tmp_path / "providers.json").write_text(json.dumps(raw))

    reloaded = make_service(tmp_path)
    ids = {p.provider_id for p in reloaded.list()}
    assert ids == {"openrouter", "claude_code"}
    gone = reloaded.get("claude_code")
    assert gone.enabled is False and gone.healthy is False
    assert gone.last_error == REMOVED_KINDS["claude_code"]
    assert not any("claude-x" in t.target_id for t in reloaded.route_targets())

    with TestClient(create_app(build_deps(providers=reloaded))) as client:
        listed = client.get("/api/providers")
        assert listed.status_code == 200, listed.text
        rows = {p["provider_id"]: p for p in listed.json()}
        assert "removed from derate" in rows["claude_code"]["last_error"]
        assert client.get("/api/providers/kinds").status_code == 200
