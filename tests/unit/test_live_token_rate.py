"""Streamed tokens reach the throughput window while they stream.

The cluster graph's response blocks are emitted at ``tokens_per_sec`` off the
1 Hz metrics frame. When tokens were only counted at ``complete()``, that rate
stayed at zero for the whole decode and then appeared, all at once, after the
response had finished -- the graph drew the reply after it was over. These pin
the live path: the rate moves during the stream, a token is never counted
twice, and a fast stream cannot overrun the window's fixed-size buffer.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx

from backend.cluster.telemetry import RequestTrace
from backend.contracts import RouteTarget, TargetKind
from backend.serving.gateway import GatewaySettings
from backend.serving.gateway.proxy import UpstreamProxy, _StreamAccounting
from backend.serving.gateway.stats import StatsRegistry, TargetStats, live_counter


def test_rate_rises_while_streaming_not_after() -> None:
    st = TargetStats("t")
    st.begin()
    st.note_tokens(40, now=100.0)
    st.note_tokens(40, now=101.0)
    assert st.tokens_per_sec(10.0, now=101.0) == 8.0
    assert st.outstanding == 1, "nothing settled yet: the rate came from the live path"


def test_complete_adds_only_what_streaming_did_not() -> None:
    st = TargetStats("t")
    st.begin()
    st.note_tokens(30, now=100.0)
    st.complete(tokens=30, duration_s=1.0, now=100.5, already_counted=30)
    assert st.tokens_per_sec(10.0, now=100.5) == 3.0, "a streamed token is never counted twice"
    assert st.total_tokens == 30


def test_upstream_usage_above_the_frame_count_tops_up_the_difference() -> None:
    st = TargetStats("t")
    st.begin()
    st.note_tokens(20, now=100.0)
    st.complete(tokens=25, duration_s=1.0, now=100.5, already_counted=20)
    assert st.tokens_per_sec(10.0, now=100.5) == 2.5


def test_non_streaming_still_counts_at_complete() -> None:
    st = TargetStats("t")
    st.begin()
    st.complete(tokens=50, duration_s=2.0, now=100.0)
    assert st.tokens_per_sec(10.0, now=100.0) == 5.0


def test_a_fast_stream_does_not_overrun_the_window() -> None:
    # 1000 tok/s for 10 s, one token per chunk. Unbucketed, 10 000 entries
    # into a 512-slot deque would keep only the last half second.
    st = TargetStats("t")
    for i in range(10_000):
        st.note_tokens(1, now=100.0 + i / 1000)
    assert st.tokens_per_sec(10.0, now=109.999) == 1000.0


def test_stream_accounting_reports_each_token_as_it_passes() -> None:
    seen: list[int] = []
    acc = _StreamAccounting(0.0, on_tokens=seen.append)
    acc.note_chunk(b'data: {"a":1}\n\ndata: {"a":2}\n\n', 0.1)
    acc.note_chunk(b'data: {"a":3}\n\n', 0.2)
    acc.note_chunk(b"data: [DONE]\n\n", 0.3)
    assert seen == [2, 1]
    assert acc.live == 3 == acc.usage.tokens


def test_a_failing_live_counter_never_breaks_the_stream() -> None:
    def boom(_: int) -> None:
        raise RuntimeError("metrics down")

    acc = _StreamAccounting(0.0, on_tokens=boom)
    acc.note_chunk(b'data: {"a":1}\n\n', 0.1)
    assert acc.usage.tokens == 1
    assert acc.live == 0, "nothing was counted live, so settle adds it all"


# ---------------------------------------------------------------------------
# Per client key: an app's wire on the Cluster tab shows only the tok/s its
# own key is drawing right now, so the gateway counts the same live window per
# key, apart from the targets the cluster total sums.
# ---------------------------------------------------------------------------


def test_key_windows_are_kept_apart_from_the_cluster_total() -> None:
    reg = StatsRegistry()
    reg.get("d-1").note_tokens(40, now=100.0)
    reg.note_key("k-hermes", 40, now=100.0)
    assert reg.total_tokens_per_sec(10.0, now=100.0) == 4.0, "a key's tokens are not counted twice"
    assert reg.key_rates(10.0, now=100.0) == {"k-hermes": 4.0}


def test_an_idle_key_has_no_rate_and_no_window() -> None:
    """Only a key drawing tokens is reported, and an idle key's window is
    dropped rather than kept until restart for every key ever seen."""
    reg = StatsRegistry()
    reg.note_key("k-hermes", 40, now=100.0)
    assert reg.key_rates(10.0, now=111.0) == {}
    assert reg._by_key == {}
    reg.note_key("k-hermes", 10, now=112.0)
    assert reg.key_rates(10.0, now=112.0) == {"k-hermes": 1.0}, "it comes back the moment it draws again"


def test_a_keyless_or_empty_note_records_nothing() -> None:
    reg = StatsRegistry()
    reg.note_key(None, 40)
    reg.note_key("k", 0)
    reg.note_key("k", -3)
    assert reg._by_key == {}


def test_live_counter_feeds_the_key_beside_the_target() -> None:
    reg = StatsRegistry()
    target = reg.get("d-1")
    note = live_counter(target, reg, "k")
    note(5)
    assert target.tokens_per_sec(10.0) == 0.5
    assert reg.key_rates(10.0) == {"k": 0.5}
    assert live_counter(target, reg, None) == target.note_tokens, "no key: the target's own counter, unchanged"


def test_the_metrics_frame_carries_only_keys_drawing_tokens() -> None:
    from backend.serving.gateway.metrics import MetricsHub

    class _Nothing:
        def all(self):
            return []

        def list(self):
            return []

    reg = StatsRegistry()
    reg.note_key("k-hermes", 50)
    hub = MetricsHub(registry=_Nothing(), deployments=_Nothing(), stats=reg, settings=GatewaySettings())
    window = GatewaySettings().metrics_rate_window_s
    assert hub.snapshot()["keys"] == [{"key_id": "k-hermes", "tokens_per_sec": round(50 / window, 1)}]


def test_a_streamed_request_lands_on_its_key_once() -> None:
    """Through forward() for real: the frames stream to the key's window as
    they pass, and settle adds only what the frame count missed."""

    async def run() -> None:
        frames = [b'data: {"a":1}\n\n', b'data: {"a":2}\n\n', b'data: {"a":3}\n\n', b"data: [DONE]\n\n"]

        class _Frames(httpx.AsyncByteStream):
            async def __aiter__(self):
                for frame in frames:
                    yield frame

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Frames())

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            proxy = UpstreamProxy(GatewaySettings(), client=client)
            stats = StatsRegistry()
            trace = RequestTrace(request_id="r-1", served_name="m")
            trace.key_id = "k-hermes"
            target = RouteTarget(
                target_id="d-1", kind=TargetKind.LOCAL, backend_url="http://upstream",
                weight=1.0, outstanding=0, healthy=True, admitting=True,
                strength=1.0, cost_per_mtok=None,
            )
            attempt = await proxy.forward(
                selection=SimpleNamespace(target=target), path="/chat/completions",
                body={"model": "m", "messages": []}, client_headers={}, api_key=None,
                stats=stats, streaming=True, trace=trace,
            )
            async for _ in attempt.response.body_iterator:
                pass
            window = 60.0
            assert stats.key_rates(window)["k-hermes"] * window == 3
            assert stats.get("d-1").tokens_per_sec(window) * window == 3
        finally:
            await client.aclose()

    asyncio.run(run())
