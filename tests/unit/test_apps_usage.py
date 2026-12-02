"""AppUsage folds the archive's hourly rollups per key."""

from backend.serving.apps import usage as mod


def test_usage_sums_the_window_and_the_last_two_hours(monkeypatch):
    now = 10 * 86400 + 5400  # 1h30 into an hour bucket
    hour = (now // 3600) * 3600
    rows = [
        {"group": {"key_id": "a"}, "bucket": hour, "tokens_in": 10, "tokens_out": 5, "requests": 1},
        {"group": {"key_id": "a"}, "bucket": hour - 3600, "tokens_in": 20, "tokens_out": 0, "requests": 2},
        {"group": {"key_id": "a"}, "bucket": hour - 7200, "tokens_in": 100, "tokens_out": 0, "requests": 4},
        {"group": {"key_id": "zzz"}, "bucket": hour, "tokens_in": 999, "tokens_out": 0, "requests": 9},
    ]
    calls = []
    monkeypatch.setattr(mod.tquery, "usage", lambda archive, **kw: calls.append(kw) or {"rows": rows})
    u = mod.AppUsage(lambda: object(), clock=lambda: now)
    got = u.for_keys(["a", "b"])
    assert got["a"]["tokens_in"] == 130 and got["a"]["requests"] == 7
    assert got["a"]["recent_tokens"] == 35 and got["a"]["recent_requests"] == 3
    assert got["b"]["requests"] == 0, "a key that sent nothing has used nothing"
    assert "zzz" not in got
    u.for_keys(["b", "a"])
    assert len(calls) == 1, "cached for TTL_S"


def test_no_archive_is_no_reading():
    assert mod.AppUsage(lambda: None).for_keys(["a"]) == {}
