"""Durable telemetry: journal, collection, archive, rollups, retention.

No network and no GPU. The one thing every test here is really guarding is
that a telemetry failure stays a telemetry failure: nothing in this subsystem
may block a caller, break a request, or leak a key.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import sqlite3
import threading
import time
from contextlib import contextmanager

import pytest

from control_plane.models.deploy.events import FIT_MISS, EventBus
from control_plane.cluster.telemetry import KIND_SAMPLE, RequestRecord, RequestTrace
from control_plane.cluster.telemetry.archive import Archive
from control_plane.cluster.telemetry.events import SOURCE_DEPLOY, GatewayEvents, journal_events
from control_plane.cluster.telemetry.hist import Hist, merged
from control_plane.cluster.telemetry.journal import Journal
from control_plane.cluster.telemetry.loghandler import install, uninstall
from control_plane.cluster.telemetry.query import nodes as q_nodes
from control_plane.cluster.telemetry.query import pick_step, requests as q_requests
from control_plane.cluster.telemetry.query import resolve_window
from control_plane.cluster.telemetry.retention import STEP_1H, STEP_1M, compact
from control_plane.cluster.telemetry.service import Telemetry


@pytest.fixture
def journal(tmp_path):
    j = Journal(tmp_path / "journal.db", node_id="spark-01")
    j.start()
    yield j
    j.close()


@pytest.fixture
def archive(tmp_path):
    a = Archive(tmp_path / "archive.db")
    yield a
    a.close()


def drain(journal: Journal, timeout: float = 5.0) -> None:
    """Block until everything appended is committed and readable."""
    assert journal.sync(timeout), "the journal writer did not settle"


# ---------------------------------------------------------------------------
# journal
# ---------------------------------------------------------------------------


def test_a_row_survives_the_process_that_wrote_it(tmp_path):
    """The whole point: a restart must not lose what came before it."""
    first = Journal(tmp_path / "j.db", node_id="spark-01")
    first.start()
    first.append("sample", {"ts": 1.0, "power_w": 71.0})
    first.close()

    second = Journal(tmp_path / "j.db")
    assert second.node_id == "spark-01", "node identity is persisted, not re-derived"
    rows = second.read(0, 10)["rows"]
    assert len(rows) == 1
    assert json.loads(rows[0]["body"])["power_w"] == 71.0


def test_appending_never_blocks_the_caller(journal):
    """The request path is a caller. It may not wait on a disk."""
    journal.append("sample", {"ts": 1.0})  # prime any lazy setup
    began = time.monotonic()
    for i in range(5000):
        journal.append("request", {"request_id": f"r-{i}", "ts": float(i)})
    elapsed = time.monotonic() - began
    assert elapsed < 0.5, f"5000 appends took {elapsed:.2f}s"


def test_overflow_drops_the_oldest_and_counts_it(tmp_path):
    """Drop-oldest, like EventBus. A stalled producer is worse than a gap."""
    j = Journal(tmp_path / "j.db", node_id="n", queue_max=100)
    # Deliberately not started: with no writer thread the buffer must overflow
    # rather than grow without bound.
    for i in range(250):
        j.append("sample", {"i": i})
    assert j.stats()["queued"] == 100
    assert j.stats()["dropped"] == 150
    j.flush()
    kept = [json.loads(r["body"])["i"] for r in j.read(0, 500)["rows"]]
    assert kept == list(range(150, 250)), "the newest rows are the ones kept"


def test_reading_acknowledges_and_lets_the_journal_trim(journal):
    for i in range(10):
        journal.append("sample", {"i": i})
    drain(journal)
    assert journal.stats()["shipped_hwm"] == 0
    journal.read(since=4, limit=10)
    assert journal.stats()["shipped_hwm"] == 4, "asking for >4 acknowledges 1..4"


def test_trim_keeps_rows_that_were_never_collected(tmp_path):
    now = [1000.0]
    j = Journal(tmp_path / "j.db", node_id="n", retention_s=10.0, clock=lambda: now[0])
    for i in range(10):
        j.append("sample", {"i": i})
    j.flush()
    now[0] += 3600.0  # every row is now far past the retention horizon
    assert j.trim() == 0, "uncollected rows outlive their retention window"
    j.read(since=5, limit=10)  # acknowledge the first five
    assert j.trim() == 5
    assert [json.loads(r["body"])["i"] for r in j.read(0, 20)["rows"]] == list(range(5, 10))


# -- the size cap ------------------------------------------------------------
#
# This block exists because `_enforce_size` had no coverage at all -- no test
# ever passed `max_bytes` -- and two bugs shipped through the hole and met.
# `PRAGMA auto_vacuum=INCREMENTAL` was issued after `PRAGMA journal_mode=WAL`,
# which silently refuses it, so every `PRAGMA incremental_vacuum` was a no-op
# and `_file_bytes` could never fall back under the cap; and the gap marker was
# written inside the eviction loop, into the table the loop was draining, so
# `if not rows` could never fire either. On a real coordinator that produced a
# 540 MB journal holding one row, 371,530 identical warnings in one minute,
# and total loss of the node's telemetry.


def _fill_journal(path, rows=4000, size=200, start=1000.0):
    """Rows straight into the file, bypassing the writer thread, so a test
    controls exactly how many trim passes run."""
    conn = sqlite3.connect(path, isolation_level=None)
    # One transaction, not four thousand. Autocommit here means an fsync per
    # row and turns a 20 ms fixture into a 6 s one.
    conn.execute("BEGIN")
    conn.executemany(
        "INSERT INTO journal(ts, kind, body) VALUES(?, ?, ?)",
        [(start + i * 0.01, "log", json.dumps({"m": "z" * size})) for i in range(rows)],
    )
    conn.execute("COMMIT")
    conn.close()


def _journal_pages(path):
    conn = sqlite3.connect(path)
    try:
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        return (
            conn.execute("PRAGMA page_count").fetchone()[0] * page,
            conn.execute("PRAGMA freelist_count").fetchone()[0] * page,
        )
    finally:
        conn.close()


def test_a_new_journal_really_is_incremental_auto_vacuum(tmp_path):
    """The regression that would have caught all of it, in one line.

    `PRAGMA auto_vacuum` has to be set before `journal_mode` fixes the page
    size. Afterwards SQLite refuses the change and reports no error, so this
    is invisible everywhere except here.
    """
    j = Journal(tmp_path / "j.db", node_id="n")
    conn = sqlite3.connect(tmp_path / "j.db")
    assert conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    conn.close()
    j.close()


def test_trimming_at_the_cap_reclaims_the_file_and_terminates(tmp_path):
    """The cap must be satisfiable. Before the fix it was not: freed pages
    stayed in the file, so the loop evicted everything and still did not fit."""
    path = tmp_path / "j.db"
    j = Journal(path, node_id="n", max_bytes=200_000, batch_rows=64)
    _fill_journal(path)
    assert _journal_pages(path)[0] > 200_000

    deleted = j.trim()  # hung forever before the fix

    size, free = _journal_pages(path)
    assert size <= 200_000, "the cap is not satisfiable if the file cannot shrink"
    assert free == 0, "PRAGMA incremental_vacuum must be stepped to completion"
    assert deleted, "something had to go"
    kept = j.read(0, 5000)["rows"]
    assert len(kept) > 100, "evicting the whole journal to satisfy a cap is not a trim"


def test_one_trim_pass_writes_one_gap_not_one_per_batch(tmp_path):
    """The gap goes in after the loop, never inside it.

    Writing it per batch put a row into the table being drained, which is what
    made the loop unable to see an empty table -- and it logged a warning each
    lap. A pass is one hole, and it is announced once.
    """
    path = tmp_path / "j.db"
    j = Journal(path, node_id="n", max_bytes=200_000, batch_rows=64)
    _fill_journal(path)

    seen = []
    handler = logging.Handler()
    handler.emit = lambda record: seen.append(record.getMessage())
    log = logging.getLogger("control_plane.cluster.telemetry.journal")
    log.addHandler(handler)
    try:
        j.trim()
    finally:
        log.removeHandler(handler)

    gaps = [
        json.loads(r["body"])
        for r in j.read(0, 5000)["rows"]
        if r["kind"] == "event"
    ]
    assert len(gaps) == 1, f"one pass, one gap; got {len(gaps)}"
    assert len(seen) == 1, f"one pass, one warning; got {len(seen)}"
    assert gaps[0]["reason"] == "journal_size_cap"
    assert gaps[0]["to_ts"] > gaps[0]["from_ts"], (
        "a zero-width gap is not a fact -- 772 of them reached a live archive"
    )


def test_the_cap_terminates_even_when_the_file_cannot_shrink(tmp_path):
    """A journal on a file that predates the pragma fix, with the migration
    refused. Reclamation is impossible, so the cap can never be met -- and the
    loop must still stop rather than evict forever."""
    path = tmp_path / "j.db"
    Journal(path, node_id="n").close()
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=DELETE")  # undo it the way the bug did
    conn.execute("PRAGMA auto_vacuum=NONE")
    conn.execute("VACUUM")
    conn.close()
    assert sqlite3.connect(path).execute("PRAGMA auto_vacuum").fetchone()[0] == 0

    j = Journal(path, node_id="n", max_bytes=200_000, batch_rows=64)
    j._migrated = True  # the read-only-volume case: conversion did not happen
    _fill_journal(path)
    j.trim()  # must return; before the fix this never did


def test_a_journal_written_before_the_fix_is_converted(tmp_path):
    """...and when the conversion *can* run, it does, on the trim thread
    rather than at open -- opening happens before the node agent binds."""
    path = tmp_path / "j.db"
    Journal(path, node_id="n").close()
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA auto_vacuum=NONE")
    conn.execute("VACUUM")
    conn.close()

    j = Journal(path, node_id="n")
    assert sqlite3.connect(path).execute("PRAGMA auto_vacuum").fetchone()[0] == 0, (
        "opening must not pay for the migration; startup blocks on it"
    )
    j.trim()
    assert sqlite3.connect(path).execute("PRAGMA auto_vacuum").fetchone()[0] == 2


def test_the_journal_size_cap_is_settable_from_the_environment(monkeypatch):
    """DERATE_TELEMETRY_MAX_BYTES is documented in docs/CONTRACTS.md and did
    nothing: the reader had no callers, because the constant was the default.
    It is the first knob anyone reaches for when a journal misbehaves."""
    from control_plane.cluster.telemetry import config as tconfig

    monkeypatch.setenv("DERATE_TELEMETRY_MAX_BYTES", "12345")
    assert tconfig.journal_max_bytes() == 12345


def test_paging_is_stable_and_covers_every_row(journal):
    for i in range(1000):
        journal.append("sample", {"i": i})
    drain(journal)
    seen, cursor = [], 0
    while True:
        page = journal.read(cursor, limit=100)
        if not page["rows"]:
            break
        seen.extend(json.loads(r["body"])["i"] for r in page["rows"])
        cursor = page["next"]
    assert seen == list(range(1000))


# ---------------------------------------------------------------------------
# archive and collection
# ---------------------------------------------------------------------------


def _rows(n, kind="sample", ts=1000.0, start_seq=1):
    return [
        {
            "seq": start_seq + i,
            "ts": ts + i,
            "kind": kind,
            "body": json.dumps({"ts": ts + i, "power_w": 70.0 + i, "i": i}),
        }
        for i in range(n)
    ]


def test_ingest_is_idempotent_under_replay(archive):
    payload = {"rows": _rows(50), "next": 50, "head": 50, "dropped": 0}
    archive.ingest("spark-01", payload)
    archive.ingest("spark-01", payload)
    archive.ingest("spark-01", payload)
    assert archive.status()["rows"]["samples"] == 50
    assert archive.cursor_for("spark-01") == 50


def test_a_cursor_never_goes_backwards(archive):
    archive.ingest("n", {"rows": _rows(10), "next": 10, "head": 10})
    archive.ingest("n", {"rows": [], "next": 3, "head": 10})
    assert archive.cursor_for("n") == 10


def test_one_unreachable_node_does_not_stop_the_others(tmp_path, archive):
    from control_plane.cluster.telemetry.collector import Collector

    good = Journal(tmp_path / "good.db", node_id="good")
    good.start()
    for i in range(20):
        good.append("sample", {"i": i})
    drain(good)

    class Dead:
        async def get_json(self, url, timeout, headers=None, **_):
            raise ConnectionError("no route to host")

    collector = Collector(
        archive, client=Dead(), agents=lambda: {"dead": "http://10.0.0.9:8081"}
    )
    collector.add_local("good", good)
    collected = asyncio.run(collector.poll_once())
    good.close()

    assert collected["good"] == 20
    by_node = {n["node_id"]: n for n in archive.status()["nodes"]}
    assert by_node["good"]["last_seq"] == 20
    assert "ConnectionError" in by_node["dead"]["last_error"]


def test_a_backlog_drains_over_several_capped_polls(tmp_path, archive):
    from control_plane.cluster.telemetry.collector import Collector

    j = Journal(tmp_path / "j.db", node_id="worker")
    j.start()
    for i in range(5000):
        j.append("sample", {"ts": 1000.0 + i, "i": i})
    drain(j)

    calls = []

    class Agent:
        async def get_json(self, url, timeout, headers=None, **_):
            calls.append(url)
            params = dict(p.split("=") for p in url.split("?", 1)[1].split("&"))
            return j.read(int(params["since"]), int(params["limit"]))

    collector = Collector(
        archive,
        client=Agent(),
        agents=lambda: {"worker": "http://10.0.0.2:8081"},
        max_rows=1000,
    )
    total = asyncio.run(collector.poll_once())
    j.close()
    assert total["worker"] == 5000
    assert len(calls) == 6, "five full pages plus the one that came up short"
    assert archive.status()["rows"]["samples"] == 5000


# ---------------------------------------------------------------------------
# rollups
# ---------------------------------------------------------------------------


def _fill(archive, *, hours=2, seed=3):
    rng = random.Random(seed)
    now = 1_700_000_000.0
    start = now - hours * 3600
    rows, seq = [], 0
    for i in range(hours * 3600):
        seq += 1
        ts = start + i
        rows.append(
            {
                "seq": seq,
                "ts": ts,
                "kind": "sample",
                "body": json.dumps(
                    {
                        "memory_used": 100 + i,
                        "memory_total": 1000,
                        "power_w": 70.0 + (i % 10),
                        "temp_c": 60.0,
                        "util_pct": 50.0,
                        "gpu_memory_used": 50,
                        "host_memory_available": 900,
                        "swap_used": 0,
                    }
                ),
            }
        )
        if i % 4 == 0:
            seq += 1
            rows.append(
                {
                    "seq": seq,
                    "ts": ts,
                    "kind": "request",
                    "body": json.dumps(
                        {
                            "request_id": f"r-{i}",
                            "served_name": "gpt-oss-120b",
                            "target_id": "d-1",
                            "status": 200,
                            "tokens": 10,
                            "prompt_tokens": 5,
                            "duration_ms": rng.lognormvariate(4, 1),
                            "ttft_ms": rng.lognormvariate(3, 1),
                        }
                    ),
                }
            )
    archive.ingest("spark-01", {"rows": rows, "next": seq, "head": seq}, trusted=True)
    return now


def test_hourly_averages_are_weighted_by_their_minutes(archive):
    now = _fill(archive)
    compact(archive, now=now)
    for hour in archive.conn.execute(
        "SELECT bucket, n, power_w_avg FROM rollup_samples WHERE step = ?", (STEP_1H,)
    ).fetchall():
        lo, hi = hour["bucket"], hour["bucket"] + STEP_1H
        raw = archive.conn.execute(
            "SELECT COUNT(*) AS n, AVG(power_w) AS a FROM samples WHERE ts >= ? AND ts < ?",
            (lo, hi),
        ).fetchone()
        assert hour["n"] == raw["n"]
        assert hour["power_w_avg"] == pytest.approx(raw["a"])


def test_an_hourly_percentile_is_exact_not_an_average_of_percentiles(archive):
    """The property the histogram blobs exist for."""
    now = _fill(archive)
    compact(archive, now=now)
    hours = archive.conn.execute(
        "SELECT bucket, n, duration_hist FROM rollup_requests WHERE step = ?", (STEP_1H,)
    ).fetchall()
    assert hours, "nothing rolled"
    for hour in hours:
        lo, hi = hour["bucket"], hour["bucket"] + STEP_1H
        truth = Hist()
        for row in archive.conn.execute(
            "SELECT duration_ms FROM requests WHERE ts >= ? AND ts < ?", (lo, hi)
        ):
            truth.add(row["duration_ms"])
        rolled = Hist.from_blob(hour["duration_hist"])
        assert rolled.buckets == truth.buckets
        assert rolled.pct(0.99) == truth.pct(0.99)
        assert hour["n"] == truth.count


def test_histograms_merge_exactly_through_their_storage_form():
    rng = random.Random(11)
    values = [rng.lognormvariate(3, 1) for _ in range(20_000)]
    whole = Hist()
    for v in values:
        whole.add(v)
    parts = []
    for offset in range(60):
        part = Hist()
        for v in values[offset::60]:
            part.add(v)
        parts.append(Hist.from_blob(part.to_blob()))
    assert merged(parts).buckets == whole.buckets


def test_a_late_arriving_backlog_is_rolled_not_missed(archive):
    """A worker unreachable for an hour delivers into already-rolled buckets."""
    now = _fill(archive, hours=1)
    compact(archive, now=now)
    before = archive.conn.execute(
        "SELECT SUM(n) AS n FROM rollup_samples WHERE step = ?", (STEP_1M,)
    ).fetchone()["n"]

    late = [
        {
            "seq": 900_000 + i,
            "ts": now - 3600 + i,
            "kind": "sample",
            "body": json.dumps({"power_w": 1.0, "memory_used": 1}),
        }
        for i in range(30)
    ]
    archive.ingest("spark-02", {"rows": late, "next": 900_030, "head": 900_030})
    compact(archive, now=now)
    after = archive.conn.execute(
        "SELECT SUM(n) AS n FROM rollup_samples WHERE step = ?", (STEP_1M,)
    ).fetchone()["n"]
    assert after == before + 30, "late rows were rolled, not silently dropped"


def test_retention_deletes_past_the_horizon(archive, monkeypatch):
    from control_plane.cluster.telemetry import config as tconfig

    monkeypatch.setattr(tconfig, "SAMPLES_RAW_RETENTION_S", 1800.0)
    now = _fill(archive, hours=2)
    compact(archive, now=now)
    oldest = archive.conn.execute("SELECT MIN(ts) AS t FROM samples").fetchone()["t"]
    assert oldest >= now - 1800.0
    # The rollups outlive the raw rows they summarise. That is the trade.
    assert archive.conn.execute(
        "SELECT COUNT(*) AS n FROM rollup_samples WHERE bucket < ?", (now - 1800.0,)
    ).fetchone()["n"] > 0


def test_an_archive_written_before_the_fix_is_converted_by_compaction(tmp_path):
    """Not at open, like the journal's: `Archive` is built inside start_node
    before the gateway binds, and a VACUUM at the 16 GiB ceiling is ~48s of
    silence. Compaction already runs on a worker thread every 60s."""
    path = tmp_path / "a.db"
    Archive(path).close()
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA auto_vacuum=NONE")
    conn.execute("VACUUM")
    conn.close()
    assert sqlite3.connect(path).execute("PRAGMA auto_vacuum").fetchone()[0] == 0

    a = Archive(path)
    try:
        assert sqlite3.connect(path).execute("PRAGMA auto_vacuum").fetchone()[0] == 0, (
            "opening must not pay for it; startup blocks on the open"
        )
        compact(a, now=time.time())
        assert sqlite3.connect(path).execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    finally:
        a.close()


def test_gaps_are_aged_out_and_the_meaningless_ones_dropped(archive):
    """`gaps` was the one table with no horizon, and _envelope() returns every
    gap overlapping a window on every history query -- so an accumulation of
    them is payload on every poll of every screen. A live archive reached 773
    rows, 772 of them zero-width, and a three-row log response was 74 KB."""
    from control_plane.cluster.telemetry import config as tconfig

    now = _fill(archive, hours=2)
    archive.note_gap("spark-01", now - 300, now - 240, "journal_size_cap")
    archive.note_gap("spark-01", now - 100, now - 100, "journal_size_cap")  # zero width
    old = now - tconfig.EVENTS_RETENTION_S - 86400.0
    archive.note_gap("spark-01", old, old + 60, "journal_size_cap")

    compact(archive, now=now)

    kept = archive.conn.execute("SELECT from_ts, to_ts FROM gaps").fetchall()
    assert len(kept) == 1, "the stale one ages out, the zero-width one is not a fact"
    assert kept[0]["to_ts"] > kept[0]["from_ts"]


# ---------------------------------------------------------------------------
# query
# ---------------------------------------------------------------------------


def test_auto_step_never_asks_for_a_million_rows():
    now = time.time()
    assert pick_step("auto", now - 1800, now) == "raw"
    assert pick_step("auto", now - 3 * 86400, now) == "1m"
    assert pick_step("auto", now - 200 * 86400, now) == "1h"
    assert pick_step("raw", now - 200 * 86400, now) == "raw", "an explicit ask wins"


def test_relative_windows():
    now = time.time()
    assert resolve_window("-1h")[0] == pytest.approx(now - 3600, abs=2)
    assert resolve_window("2d")[0] == pytest.approx(now - 172800, abs=2)


def test_a_query_says_which_resolution_answered_it(archive):
    now = _fill(archive)
    compact(archive, now=now)
    raw = q_nodes(archive, from_ts=now - 3600, to_ts=now, step="raw")
    assert raw["resolution"] == "raw"
    rolled = q_requests(archive, from_ts=now - 3600, to_ts=now, step="1m")
    assert rolled["resolution"] == "1m"
    assert "ttft" in rolled["requests"][0], "rollups answer in percentiles"


def test_a_trimmed_window_reads_as_trimmed_not_as_quiet(archive):
    """A flat line has two causes and they must be distinguishable."""
    now = 1_700_000_000.0
    archive.note_gap("spark-01", now - 600, now - 300, "archive_size_cap")
    answer = q_nodes(archive, from_ts=now - 3600, to_ts=now, step="raw")
    assert answer["samples"] == []
    assert answer["gaps"] and answer["gaps"][0]["reason"] == "archive_size_cap"


# ---------------------------------------------------------------------------
# events
# ---------------------------------------------------------------------------


def test_every_event_reaches_the_journal_even_under_burst(journal):
    """A tap, not a subscriber: the subscriber queue drops its oldest."""
    bus = EventBus()
    journal_events(bus, journal, SOURCE_DEPLOY)

    def burst():
        for i in range(500):
            bus.emit(FIT_MISS, deployment_id=f"d-{i}", predicted_total=i)

    threads = [threading.Thread(target=burst) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    drain(journal)
    rows = [r for r in journal.read(0, 5000)["rows"] if r["kind"] == "event"]
    assert len(rows) == 2000


def test_a_broken_tap_cannot_break_event_delivery(journal):
    bus = EventBus()
    bus.add_tap(lambda event: 1 / 0)
    journal_events(bus, journal, SOURCE_DEPLOY)
    bus.emit("state_changed", deployment_id="d-1")
    drain(journal)
    assert len(journal.read(0, 10)["rows"]) == 1


def test_gateway_events_carry_their_source(journal):
    events = GatewayEvents(sink=journal)
    events.breaker_opened("d-1", failures=3, cooldown_s=30.0)
    drain(journal)
    body = json.loads(journal.read(0, 10)["rows"][0]["body"])
    assert body["source"] == "gateway"
    assert body["type"] == "breaker_opened"
    assert body["target_id"] == "d-1"


# ---------------------------------------------------------------------------
# logs
# ---------------------------------------------------------------------------


class _FakeRedactor:
    def __init__(self, secret):
        self.secret = secret

    def scrub(self, text):
        return text.replace(self.secret, "***")


def test_a_key_never_reaches_the_journal(journal):
    """The redaction backstop the gateway loggers have never had."""
    secret = "sk-live-0123456789abcdefghijklmnop"
    handler = install(journal, level="INFO", redactor=_FakeRedactor(secret))
    assert handler is not None
    try:
        logging.getLogger("gateway.proxy").error("auth failed for %s", secret)
        drain(journal)
        blob = json.dumps(journal.read(0, 100)["rows"])
        assert secret not in blob
        assert "***" in blob
    finally:
        uninstall()


def test_debug_stays_local_and_the_journal_never_logs_itself(journal):
    install(journal, level="INFO")
    logging.getLogger().setLevel(logging.DEBUG)
    try:
        logging.getLogger("gateway.proxy").debug("chatty")
        logging.getLogger("gateway.proxy").warning("worth keeping")
        logging.getLogger("control_plane.cluster.telemetry.journal").warning("would loop")
        drain(journal)
        kept = [json.loads(r["body"]) for r in journal.read(0, 100)["rows"]]
        assert [r["message"] for r in kept] == ["worth keeping"]
    finally:
        uninstall()


@contextmanager
def _emitting_at_info(*names: str):
    """Make the named loggers actually deliver INFO to the root handler.

    Three things gate a record before any handler sees it, and the full suite
    trips all three: the root logger's own level (WARNING by default), each
    logger's level, and `propagate`. That last one is the interesting failure --
    uvicorn's stock LOGGING_CONFIG sets `propagate: False` on its loggers, so
    once anything in the suite has stood up a real uvicorn, records emitted
    there never reach root again.

    **Call `install()` inside this, not before it.** `install` reads
    `propagate` to decide whether to ALSO attach the handler directly to the
    uvicorn loggers -- so installing first and pinning after gets both the
    direct handler and the root one, and every record is journalled twice.
    That is not a bug in the handler; it is the two halves of the plumbing
    being set in the wrong order.
    """
    root = logging.getLogger()
    saved: list[tuple[logging.Logger, int, bool]] = [(root, root.level, root.propagate)]
    root.setLevel(logging.INFO)
    for name in names:
        logger = logging.getLogger(name)
        saved.append((logger, logger.level, logger.propagate))
        logger.setLevel(logging.NOTSET)
        logger.propagate = True
    try:
        yield
    finally:
        for logger, level, propagate in saved:
            logger.setLevel(level)
            logger.propagate = propagate


def test_the_access_log_is_not_journalled_but_uvicorn_errors_are(journal):
    """The one that pays for itself.

    Measured on a three-node cluster before this filter existed: uvicorn.access
    and httpx were 99.6% of every log row and 81% of the whole archive, and the
    journal was hitting its byte cap in ~30 hours against a 72-hour retention --
    which trims by writing a gap marker, so the noise was eating the
    coordinator-outage window the journal exists to provide.

    uvicorn.error is the control: startup and crash lines live there, and
    dropping the pair by their shared "uvicorn" prefix would take them too.
    """
    with _emitting_at_info("uvicorn.access", "httpx", "uvicorn.error", "gateway"):
        uninstall()
        install(journal, level="INFO")
        try:
            logging.getLogger("uvicorn.access").info('GET /agent/telemetry 1.1" 200')
            logging.getLogger("httpx").info("HTTP Request: GET http://x/agent/telemetry")
            logging.getLogger("uvicorn.error").info("Application startup complete.")
            logging.getLogger("gateway").info("gateway ready")
            drain(journal)
            kept = [json.loads(r["body"]) for r in journal.read(0, 100)["rows"]]
            assert [r["message"] for r in kept] == [
                "Application startup complete.",
                "gateway ready",
            ]
        finally:
            uninstall()


def test_an_empty_quiet_list_records_everything_again(journal):
    """The escape hatch is a real one: DERATE_TELEMETRY_QUIET_LOGGERS="" means
    record the lot, which is what the handler did before this existed."""
    with _emitting_at_info("uvicorn.access"):
        # `install` is also idempotent by returning any handler already on the
        # root logger, arguments and all ignored -- right for the one-per-process
        # caller it was written for, a trap for a test that passes `quiet`.
        uninstall()
        install(journal, level="INFO", quiet=())
        try:
            logging.getLogger("uvicorn.access").info("noisy")
            drain(journal)
            kept = [json.loads(r["body"]) for r in journal.read(0, 100)["rows"]]
            assert [r["message"] for r in kept] == ["noisy"]
        finally:
            uninstall()


def test_quiet_loggers_reads_the_environment(monkeypatch):
    from control_plane.cluster.telemetry import config as tconfig

    monkeypatch.delenv("DERATE_TELEMETRY_QUIET_LOGGERS", raising=False)
    assert tconfig.quiet_loggers() == tconfig.NOISY_LOGGERS
    monkeypatch.setenv("DERATE_TELEMETRY_QUIET_LOGGERS", "a.b , c ")
    assert tconfig.quiet_loggers() == ("a.b", "c")
    # Present and empty is "record everything", not "fall back to the default".
    monkeypatch.setenv("DERATE_TELEMETRY_QUIET_LOGGERS", "")
    assert tconfig.quiet_loggers() == ()


# ---------------------------------------------------------------------------
# records
# ---------------------------------------------------------------------------


def test_a_trace_becomes_a_record_with_milliseconds():
    trace = RequestTrace(
        request_id="r-1", served_name="m", streaming=True, body_bytes=42
    )
    record = trace.record(
        attempt_no=1, tokens=12, ttft_s=0.142, duration_s=1.5, status=200
    )
    assert isinstance(record, RequestRecord)
    assert record.ttft_ms == pytest.approx(142.0)
    assert record.duration_ms == pytest.approx(1500.0)
    assert record.attempts == 2, "attempts covers the attempt being recorded"


def test_a_record_survives_a_selection_it_does_not_understand():
    """Duck-typed on purpose: a stub selection must not raise."""
    trace = RequestTrace(request_id="r-1", served_name="m")
    record = trace.record(selection=object(), status=200)
    assert record.target_id == ""


# ---------------------------------------------------------------------------
# the switch
# ---------------------------------------------------------------------------


def test_telemetry_is_off_when_there_is_nowhere_to_write(tmp_path):
    missing = tmp_path / "nope"
    telemetry = Telemetry.from_env(root=missing)
    assert not telemetry.enabled
    assert "does not exist" in telemetry.reason
    # And the no-op sink still satisfies every producer.
    telemetry.sink.sample("n", {"ts": 1.0})
    telemetry.sink.request(RequestRecord(request_id="r", ts=1.0, served_name="m"))
    telemetry.sink.event("gateway", {"type": "x"})
    telemetry.sink.log({"level": "INFO"})
    assert telemetry.status() == {"enabled": False, "reason": telemetry.reason}


def test_the_env_switch_turns_it_off(tmp_path, monkeypatch):
    monkeypatch.setenv("DERATE_TELEMETRY", "0")
    assert not Telemetry.from_env(root=tmp_path).enabled


def test_an_enabled_bundle_records_and_stops_cleanly(tmp_path):
    telemetry = Telemetry.open(tmp_path, node_id="spark-01")
    try:
        assert telemetry.enabled
        telemetry.sink.event("gateway", {"type": "x"})
        drain(telemetry.journal)
        assert telemetry.status()["journal"]["rows"] == 1
    finally:
        asyncio.run(telemetry.stop())


# ---------------------------------------------------------------------------
# cost
# ---------------------------------------------------------------------------


def test_the_writer_batches_instead_of_committing_per_row(tmp_path):
    """The regression the load harness caught.

    append() used to set the writer's wake event on every row, so under load
    the writer committed one transaction per request and burned three times
    the CPU. Waking only on a full batch is what makes batch_rows mean
    anything; the interval timer still covers a quiet node.
    """
    j = Journal(tmp_path / "j.db", node_id="n", batch_rows=100)
    try:
        for _ in range(99):
            j.append("sample", {"ts": 1.0})
        assert not j._wake.is_set(), "a partial batch must not wake the writer"
        j.append("sample", {"ts": 1.0})
        assert j._wake.is_set(), "a full batch must"
    finally:
        j.close()


def test_a_quiet_node_still_persists_without_filling_a_batch(tmp_path):
    j = Journal(tmp_path / "j.db", node_id="n", batch_rows=1000, batch_interval_s=0.05)
    j.start()
    try:
        j.append("sample", {"ts": 1.0})  # nowhere near a full batch
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if j.read(0, 10)["rows"]:
                break
            time.sleep(0.02)
        assert j.read(0, 10)["rows"], "the interval timer must commit a partial batch"
    finally:
        j.close()


def test_rows_are_not_lost_when_a_write_fails(tmp_path, monkeypatch):
    """A batch is taken from the buffer before it is committed. If the commit
    fails, those rows must go back rather than vanish."""
    import sqlite3

    from control_plane.cluster.telemetry import journal as journal_module

    j = Journal(tmp_path / "j.db", node_id="n")
    for i in range(10):
        j.append("sample", {"i": i})

    real_connect = journal_module._connect
    state = {"fail": True}

    class FailsOnce:
        """A connection that refuses its first executemany, then behaves."""

        def __init__(self, conn):
            self._conn = conn

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def executemany(self, *args, **kwargs):
            if state["fail"]:
                state["fail"] = False
                raise sqlite3.OperationalError("disk I/O error")
            return self._conn.executemany(*args, **kwargs)

    monkeypatch.setattr(
        journal_module, "_connect", lambda *a, **kw: FailsOnce(real_connect(*a, **kw))
    )
    with pytest.raises(sqlite3.OperationalError):
        j.flush()
    monkeypatch.undo()

    j.flush()
    assert [json.loads(r["body"])["i"] for r in j.read(0, 50)["rows"]] == list(range(10))
    j.close()


def test_recording_a_request_is_cheap_enough_for_the_request_path(tmp_path):
    """A budget, not a benchmark: this runs inside proxy.settle()."""
    j = Journal(tmp_path / "j.db", node_id="n")
    j.start()
    try:
        trace = RequestTrace(request_id="r-1", served_name="m")
        record = trace.record(tokens=42, ttft_s=0.014, duration_s=0.12, status=200)
        j.request(record)  # warm any lazy import
        began = time.perf_counter()
        for _ in range(2000):
            j.request(record)
        per_call_us = (time.perf_counter() - began) / 2000 * 1e6
        assert per_call_us < 100, f"{per_call_us:.1f} us per recorded request"
    finally:
        j.close()


def test_a_worker_journal_reaches_the_coordinator_over_the_agent_api(tmp_path, archive):
    """The shipping leg, through the real /agent/journal route.

    A worker records while nobody is collecting, and the coordinator drains the
    backlog when it arrives. That is the case the journal exists for: there is
    no coordinator failover, so whatever a worker does not keep is lost.
    """
    from fastapi.testclient import TestClient

    from control_plane.cluster.registry.agent import NodeAgent, create_agent_app
    from control_plane.cluster.telemetry.collector import Collector
    import tests.fixtures as fixtures

    worker_profile = fixtures.NODE_PROFILES["spark-02"]

    worker_journal = Journal(tmp_path / "worker.db", node_id=worker_profile.node_id)
    worker_journal.start()
    agent = NodeAgent(worker_profile, sink=worker_journal, token="cluster-secret")

    # The worker records with no coordinator listening.
    for i in range(120):
        worker_journal.append("sample", {"ts": 1000.0 + i, "power_w": 70.0 + i % 5})
    drain(worker_journal)

    with TestClient(create_agent_app(agent)) as http:
        direct = http.get(
            "/agent/journal",
            params={"since": 0, "limit": 10},
            headers={"X-Derate-Token": "cluster-secret"},
        )
        assert direct.status_code == 200
        assert len(direct.json()["rows"]) == 10

        class ViaHttp:
            """The coordinator's AgentClient, backed by the real route."""

            async def get_json(self, url, timeout, headers=None, **_):
                path, _, query = url.partition("?")
                params = dict(p.split("=") for p in query.split("&"))
                reply = http.get(path, params=params, headers=headers)
                reply.raise_for_status()
                return reply.json()

        collector = Collector(
            archive,
            client=ViaHttp(),
            agents=lambda: {worker_profile.node_id: "http://worker:8081"},
            token=lambda node_id: "cluster-secret",
            max_rows=25,
        )
        collected = asyncio.run(collector.poll_once())

    worker_journal.close()
    assert collected[worker_profile.node_id] == 120
    assert archive.status()["rows"]["samples"] == 120
    node = archive.status()["nodes"][0]
    assert node["behind"] == 0, "the coordinator caught up with the worker's head"


def test_a_second_journal_on_one_file_says_so(tmp_path, caplog):
    """The double-bundle hazard, made audible.

    A composition root that lets start_node() and create_app() each build
    their own Telemetry gets two writer threads and two collectors on one
    SQLite file. It corrupts nothing and shows no error, which is exactly why
    it needs to announce itself.
    """
    first = Journal(tmp_path / "j.db", node_id="n")
    second = Journal(tmp_path / "j.db", node_id="n")
    try:
        with caplog.at_level(logging.WARNING):
            first.start()
            assert not caplog.records, "the first journal is not a warning"
            second.start()
        assert any("second telemetry journal" in r.message for r in caplog.records)
        assert any("runtime.telemetry" in r.message for r in caplog.records), (
            "the warning must name the fix, not just the symptom"
        )
    finally:
        second.close()
        first.close()

    # Closing releases the claim, so a later restart on the same file is quiet.
    caplog.clear()
    third = Journal(tmp_path / "j.db", node_id="n")
    with caplog.at_level(logging.WARNING):
        third.start()
    third.close()
    assert not caplog.records, "a restart after a clean close is not a hazard"


# ---------------------------------------------------------------------------
# envelope honesty
# ---------------------------------------------------------------------------


def test_strength_source_is_recorded_not_left_blank(archive):
    """It was a dead column: in the schema, on the record, never populated.

    A column that always holds "" is worse than no column, because it implies
    a fact that was never captured. The source says which evidence set a
    target's strength -- and the strength number is uninterpretable without
    it, since its unit changes with it.
    """
    trace = RequestTrace(request_id="r-1", served_name="m")
    trace.strength_source = "measured"
    record = trace.record(status=200, duration_s=0.1)
    assert record.strength_source == "measured"

    archive.ingest(
        "spark-01",
        {
            "rows": [
                {
                    "seq": 1,
                    "ts": 1_700_000_000.0,
                    "kind": "request",
                    "body": json.dumps(record.as_dict()),
                }
            ],
            "next": 1,
            "head": 1,
        },
        trusted=True,
    )
    answer = q_requests(
        archive, from_ts=1_699_999_000.0, to_ts=1_700_001_000.0, step="raw"
    )
    assert answer["requests"][0]["strength_source"] == "measured", (
        "the column must survive the round trip and reach the query surface"
    )


def test_every_history_answer_says_whether_it_survives_a_restart(archive):
    now = 1_700_000_000.0
    for answer in (
        q_nodes(archive, from_ts=now - 3600, to_ts=now, step="raw"),
        q_requests(archive, from_ts=now - 3600, to_ts=now, step="raw"),
    ):
        assert answer["durable"] is True


def test_the_ring_answers_node_history_when_there_is_no_archive(no_telemetry):
    """Telemetry off left 300 samples of per-node history stranded in RAM.

    Registry.history() had no caller anywhere in the gateway, so the only
    per-node history a node without telemetry keeps was unreachable over HTTP.
    A fallback inside the same handler, labelled, rather than a second route:
    two endpoints answering one question with different truthfulness is the
    failure this avoids.
    """
    from fastapi.testclient import TestClient

    from control_plane.serving.gateway import create_app
    from control_plane.cluster.registry.telemetry import TelemetrySample
    import tests.unit.test_gateway as gw

    now = time.time()
    rows = [
        TelemetrySample(
            ts=now - (60 - i),
            memory_used=100 + i,
            memory_total=1000,
            power_watts=70.0 + i % 5,
            temperature_c=61.0,
            utilization_pct=50.0,
        ).as_dict()
        for i in range(60)
    ]

    class RingRegistry:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def history(self, node_id, seconds=60):
            return [r for r in rows if r["ts"] >= time.time() - seconds]

    deps = gw.build_deps()
    deps.registry = RingRegistry(deps.registry)
    with TestClient(create_app(deps)) as client:
        reply = client.get("/api/history/nodes", params={"from": "-5m"})
        assert reply.status_code == 200
        body = reply.json()
        assert body["resolution"] == "ring"
        assert body["durable"] is False, "RAM history must not claim durability"
        assert body["samples"], "the ring's samples must actually come back"
        assert body["samples"] == sorted(body["samples"], key=lambda s: s["ts"])

        scoped = client.get(
            "/api/history/nodes", params={"from": "-5m", "node_id": "spark-01"}
        ).json()
        assert {s["node_id"] for s in scoped["samples"]} == {"spark-01"}

        # The streams with no ring behind them still refuse, rather than
        # inventing a fallback that would have nothing to answer from.
        for path in ("/api/history/requests", "/api/history/events"):
            assert client.get(path, params={"from": "-1h"}).status_code == 503


@pytest.fixture
def no_telemetry(monkeypatch, tmp_path):
    """Pin "this coordinator keeps no history" instead of inheriting it.

    These two tests assert a 503, and they used to pass for a reason that had
    nothing to do with them: `data_dir()` returned `/data`, which is not
    writable on a developer box, so telemetry disabled itself and there was no
    archive to answer from. Consolidating onto `control_plane/core/paths.py` fixed
    that fallback -- telemetry now resolves a writable application-state
    directory, initialises for real, and the refusal these tests exist to check
    is never reached.

    So the condition is stated rather than assumed. Same spirit as
    `test_links.py::_clean_env`: nothing here should depend on the developer's
    shell, or on which directories happen to be writable on the machine that
    ran it.
    """
    monkeypatch.setenv("DERATE_TELEMETRY", "0")
    monkeypatch.setenv("DERATE_DATA_DIR", str(tmp_path))


def test_a_registry_without_a_ring_still_refuses_honestly(no_telemetry):
    from fastapi.testclient import TestClient

    from control_plane.serving.gateway import create_app
    import tests.unit.test_gateway as gw

    with TestClient(create_app(gw.build_deps())) as client:
        reply = client.get("/api/history/nodes", params={"from": "-5m"})
        assert reply.status_code == 503
        assert reply.json()["error"]["code"] == "history_unavailable"


# ---------------------------------------------------------------------------
# composed-node lifecycle
# ---------------------------------------------------------------------------


class _WiredRegistry:
    local_node_id = "spark-01"
    _client = object()

    def agent_urls(self, include_local: bool = False) -> dict[str, str]:
        return {"spark-02": "http://10.0.0.2:8081"}


def test_starting_twice_rewires_rather_than_building_a_second_collector(tmp_path):
    """The composed node starts telemetry twice, and both halves matter.

    start_node() brings the journal up before a registry exists; the gateway's
    lifespan wires one in afterwards. Rebuilding on the second call leaks the
    first collector's task and runs two drains against one journal. Returning
    early on the second call is worse in a quieter way: the coordinator keeps
    running, and silently never collects from any worker.
    """

    async def scenario():
        telemetry = Telemetry.open(tmp_path, node_id="spark-01")
        try:
            await telemetry.start(node_id="spark-01")  # start_node(), no registry
            first = telemetry.collector
            assert [s.node_id for s in first.sources()] == ["spark-01"]

            await telemetry.start(registry=_WiredRegistry())  # gateway lifespan
            assert telemetry.collector is first, "a second collector was built"
            assert len(_collector_tasks()) == 1, "the first collector's task leaked"
            assert "spark-02" in [s.node_id for s in telemetry.collector.sources()], (
                "rewiring must reach workers the first call could not see"
            )
        finally:
            await telemetry.stop()
        assert not _collector_tasks(), "stop() left a collector running"

    asyncio.run(scenario())


def _collector_tasks():
    return [
        t
        for t in asyncio.all_tasks()
        if t.get_name() == "telemetry-collector" and not t.done()
    ]


def test_a_worker_does_not_drag_in_the_deployment_manager():
    """A worker runs a node agent and a journal. Nothing else.

    telemetry.service reaches EventBus for the gateway's event bus, and
    importing it at module scope put the whole deploy package -- manager,
    sparkrun, recipes -- resident in every worker process.
    """
    import subprocess
    import sys

    probe = (
        "import sys; import control_plane.cluster.telemetry.service; "
        "print(sorted(m for m in sys.modules "
        "if m.startswith('control_plane.models.deploy')))"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]", f"worker imported deploy: {out.stdout.strip()}"


def test_the_gateway_still_gets_its_event_bus():
    """Deferring the import must not cost the gateway its bus."""
    telemetry = Telemetry.disabled("test")
    events = telemetry.gateway_events
    assert events is telemetry.gateway_events, "built once, then cached"
    events.breaker_opened("d-1", failures=3, cooldown_s=30.0)


# --- additive sample columns, and the migration that adds them --------------
#
# Every test below exists because a specific way of getting this wrong is
# invisible to the type checker and to a green suite: a bitmask that averages,
# a NULL that reads as a zero, a driver that refuses one field and costs a node
# all of its telemetry.


def _sample_body(**kw):
    """A sample body carrying the eleven original keys, plus whatever is asked."""
    body = {
        "memory_used": 1, "memory_total": 2, "power_w": 10.0, "temp_c": 50.0,
        "util_pct": 5.0, "gpu_memory_used": 1, "gpu_process_count": 0,
        "host_memory_total": 3, "host_memory_available": 3, "swap_used": 0,
    }
    body.update(kw)
    return body


def _sample_rows(base, count=1, **kw):
    return [
        {"seq": i + 1, "ts": base + i, "kind": KIND_SAMPLE,
         "body": json.dumps(_sample_body(**kw))}
        for i in range(count)
    ]


def _cols(path, table="samples"):
    conn = sqlite3.connect(path)
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    finally:
        conn.close()


def _strip_new_columns(path):
    """Rewind a file to the shape it had before the additive columns existed."""
    from control_plane.cluster.telemetry.archive import _ADDITIONS

    conn = sqlite3.connect(path)
    try:
        for table, additions in _ADDITIONS.items():
            for name, _ in additions:
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {name}")
        conn.commit()
    finally:
        conn.close()


def test_an_archive_without_the_new_columns_gains_them(tmp_path):
    """The migration is the whole reason any of the new fields can ship.

    Gated on PRAGMA table_info rather than on a recorded version, because
    Archive.__init__ stamps meta.schema_version unconditionally on every open --
    so the instant SCHEMA_VERSION moved to 2 every archive in the field claimed
    to be at 2, and a ladder keyed on that would skip exactly the files that
    need converting.
    """
    path = tmp_path / "old.db"
    Archive(path).close()
    _strip_new_columns(path)
    assert "clock_throttle_bits" not in _cols(path)

    archive = Archive(path)
    archive.ingest("n1", {"rows": _sample_rows(1000.0, clock_throttle_bits=0x4),
                          "next": 2, "head": 2, "dropped": 0})
    assert "clock_throttle_bits" in _cols(path)
    assert "throttled_s" in _cols(path, "rollup_samples")
    got = archive.conn.execute("SELECT clock_throttle_bits FROM samples").fetchone()
    assert got[0] == 0x4, "the row that triggered the migration must still land"
    archive.close()


def test_the_migration_is_idempotent_and_converges_from_half_applied(tmp_path):
    """Each ALTER is its own implicit transaction, so a process killed between
    two of them leaves a half-migrated file. Asking the database what it holds
    converges; a version ladder would have stamped 'done' and never looked."""
    path = tmp_path / "half.db"
    Archive(path).close()
    _strip_new_columns(path)
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE samples ADD COLUMN clock_throttle_bits INTEGER")
    conn.commit()
    conn.close()

    archive = Archive(path)
    archive._ensure_schema()
    after = _cols(path)
    archive._migrated = False
    archive._ensure_schema()
    assert _cols(path) == after, "a second pass must add nothing"
    assert {"clock_throttle_bits", "sm_clock_mhz", "memory_pressure_pct"} <= after
    archive.close()


def test_a_failed_migration_costs_the_new_fields_and_not_the_old_ones(tmp_path):
    """A read-only or full volume must not escalate.

    Without the effective-column intersection, _SAMPLE_COLS would name columns
    that do not exist and every executemany would raise `no such column` --
    turning "seven fields missing" into "no telemetry ingested at all" for as
    long as the disk stayed full.
    """
    path = tmp_path / "ro.db"
    Archive(path).close()
    _strip_new_columns(path)

    archive = Archive(path)
    archive.conn.execute("PRAGMA query_only=1")
    archive._ensure_schema()
    assert "clock_throttle_bits" not in archive._sample_cols
    assert "memory_used" in archive._sample_cols
    archive.conn.execute("PRAGMA query_only=0")

    # The disk recovers; the next ingest migrates and widens on its own.
    archive.ingest("n1", {"rows": _sample_rows(1000.0), "next": 2, "head": 2, "dropped": 0})
    assert "clock_throttle_bits" in archive._sample_cols
    archive.close()


def test_a_row_from_an_older_agent_lands_as_null_not_zero(tmp_path):
    """The whole old-agent story, in one assertion.

    A zero here would say "checked, and this GPU is not throttled" about a node
    that never looked -- the same fabricated measurement serde.power_reading
    refuses to make about a GPU-less board.
    """
    archive = Archive(tmp_path / "mixed.db")
    archive.ingest("n1", {"rows": _sample_rows(1000.0), "next": 2, "head": 2, "dropped": 0})
    row = archive.conn.execute(
        "SELECT clock_throttle_bits, memory_pressure_pct, memory_used FROM samples"
    ).fetchone()
    assert row[0] is None and row[1] is None, "absent is not zero"
    assert row[2] == 1, "and the fields it did send still land"
    archive.close()


def test_a_bucket_of_throttle_bits_unions_rather_than_maxes(tmp_path):
    """MAX() over a bitmask silently loses the low bits.

    One second at 0x4 (power cap) and one at 0x20 (thermal) gives MAX = 0x20,
    and the power cap disappears from the record entirely. The bits are
    disjoint, so a sum of per-bit maxima reconstructs the OR exactly.
    """
    from control_plane.cluster.telemetry import retention

    archive = Archive(tmp_path / "bits.db")
    base = 1_700_000_040.0  # a minute boundary, so one bucket holds them all
    rows = [
        {"seq": 1, "ts": base, "kind": KIND_SAMPLE,
         "body": json.dumps(_sample_body(clock_throttle_bits=0x4))},
        {"seq": 2, "ts": base + 1, "kind": KIND_SAMPLE,
         "body": json.dumps(_sample_body(clock_throttle_bits=0x20))},
    ]
    archive.ingest("n1", {"rows": rows, "next": 3, "head": 3, "dropped": 0})
    retention._roll(archive.conn, archive, base - 60, base + 60, retention.STEP_1M)

    got = archive.conn.execute(
        "SELECT throttle_bits_any, throttled_s, throttle_n FROM rollup_samples"
    ).fetchone()
    assert got[0] == 0x24, "both reasons must survive the roll"
    assert got[1] == 2, "two seconds throttled"
    assert got[2] == 2, "and two samples were able to answer"
    archive.close()


def test_a_bucket_nothing_could_answer_reports_unknown_rather_than_healthy(tmp_path):
    """throttle_n is the denominator that keeps throttled_s honest.

    `NULL & mask` is NULL and `CASE WHEN NULL` falls to ELSE 0, so without a
    separate count every CPU-only and every old-agent row would read as
    "checked, not throttled" and dilute the figure toward zero.
    """
    from control_plane.cluster.telemetry import retention

    archive = Archive(tmp_path / "unknown.db")
    base = 1_700_000_040.0
    archive.ingest("n1", {"rows": _sample_rows(base, 3), "next": 9, "head": 9, "dropped": 0})
    retention._roll(archive.conn, archive, base - 60, base + 60, retention.STEP_1M)
    got = archive.conn.execute(
        "SELECT n, throttled_s, throttle_n FROM rollup_samples"
    ).fetchone()
    assert got[0] == 3, "the bucket saw three samples"
    assert got[2] == 0, "none of which could answer the throttle question"
    assert got[1] == 0
    # n > 0 with throttle_n == 0 is what lets a reader render "--" instead of
    # "0 s throttled". Collapsing the two is the bug.
    archive.close()


def test_an_hourly_average_ignores_the_minutes_that_had_no_reading():
    """A latent bug in the 1h roll that the first nullable column steps on.

    SUM(x_avg * n) / SUM(n) skips NULL products in the numerator while still
    counting those minutes in the denominator, so an hour half of whose minutes
    had no reading reports half the true average -- and it does so exactly
    during a fleet upgrade, when the chart is least trustworthy.
    """
    from control_plane.cluster.telemetry.retention import _weighted_avg

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE r(n INTEGER, x REAL)")
    conn.executemany("INSERT INTO r VALUES(?, ?)", [(60, 40.0)] * 30 + [(60, None)] * 30)
    naive = conn.execute("SELECT SUM(x * n) / SUM(n) FROM r").fetchone()[0]
    fixed = conn.execute(f"SELECT {_weighted_avg('x')} FROM r").fetchone()[0]
    assert naive == pytest.approx(20.0), "the shape of the bug, pinned"
    assert fixed == pytest.approx(40.0), "the average of the minutes that answered"


# --- registry events: the node facts that were only ever log lines ----------


class _Recorder:
    """A sink that keeps what it was given, and nothing else."""

    def __init__(self):
        self.events = []

    def sample(self, node_id, sample):
        pass

    def request(self, record):
        pass

    def event(self, source, event):
        self.events.append((source, event))

    def log(self, entry):
        pass

    def types(self):
        return [e["type"] for _, e in self.events]


def test_a_registry_event_records_its_subject_not_just_its_observer():
    """The archive takes events.node_id from the COLLECTOR's cursor -- the
    journal's owner. So an event the coordinator emits about spark-02 lands
    under the coordinator's id, and /api/history/events?node_id= filters the
    observer. Carrying the subject in the body is what makes it recoverable."""
    from control_plane.cluster.telemetry.events import RegistryEvents, SOURCE_REGISTRY

    sink = _Recorder()
    events = RegistryEvents(sink=sink, node_id="coordinator")
    events.node_lost("spark-02", misses=3, last_error="connection refused")

    source, event = sink.events[0]
    assert source == SOURCE_REGISTRY
    assert event["node_id"] == "spark-02", "the body names the subject"
    assert event["last_error"] == "connection refused"


def test_a_profile_change_records_what_moved_and_what_it_moved_from():
    """The reason this exists at all: both re-probe paths detect a change and
    then logged only device_class -- the one field a driver upgrade does not
    move. A driver going 580.173.02 -> 581.0.1 logged 'gb10 -> gb10'."""
    from control_plane.contracts import DeviceClass, NodeProfile
    from control_plane.cluster.registry.profiles import profile_diff
    from control_plane.cluster.telemetry.events import RegistryEvents

    def profile(**kw):
        base = dict(
            node_id="spark-01", hostname="h", address="10.0.0.1",
            device_class=DeviceClass.GB10, gpu_name="NVIDIA GB10", gpu_count=1,
            total_memory=1, addressable_memory=1, memory_bandwidth_gbps=273.0,
            compute_capability="12.1", driver_version="580.173.02",
        )
        base.update(kw)
        return NodeProfile(**base)

    changed = profile_diff(profile(), profile(driver_version="581.0.1"))
    assert changed == {"driver_version": {"from": "580.173.02", "to": "581.0.1"}}

    sink = _Recorder()
    RegistryEvents(sink=sink).profile_changed("spark-01", changed, reason="reprobe")
    assert sink.events[0][1]["changed"]["driver_version"]["from"] == "580.173.02"


def test_a_profile_that_did_not_change_records_nothing():
    """The diff is the trigger as well as the payload. Without this, a 60s
    re-probe timer would write a row a minute per node into the one table
    retention never evicts."""
    from control_plane.cluster.telemetry.events import RegistryEvents

    sink = _Recorder()
    RegistryEvents(sink=sink).profile_changed("spark-01", {}, reason="reprobe")
    assert sink.events == []


def test_a_node_going_down_and_coming_back_records_one_of_each(tmp_path):
    """Both edges must be guarded. The unhealthy branch already had
    `and state.healthy`; the recovery branch did not, and without a guard it
    would emit on every heartbeat of a healthy node forever."""
    from control_plane.cluster.registry.config import HEARTBEAT_MISSES_UNHEALTHY, RegistryConfig
    from control_plane.cluster.registry.registry import Registry
    from control_plane.cluster.telemetry.events import RegistryEvents

    sink = _Recorder()
    # tmp_path, not the default: a Registry built bare reads and WRITES the real
    # data dir, and a test that rehydrates somebody's live roster is a test that
    # can corrupt it.
    registry = Registry(
        config=RegistryConfig(data_dir=tmp_path),
        events=RegistryEvents(sink=sink, node_id="coordinator"),
    )
    registry.enroll_local(_gb10_profile())
    node_id = registry.local_node_id

    for _ in range(HEARTBEAT_MISSES_UNHEALTHY + 2):
        registry.record_health(node_id, ok=False)
    for _ in range(3):
        registry.record_health(node_id, ok=True)

    assert sink.types().count("node_lost") == 1, "once per outage, not once per miss"
    assert sink.types().count("node_recovered") == 1, "and once per recovery"


def _gb10_profile(node_id="spark-01"):
    from control_plane.contracts import DeviceClass, NodeProfile

    return NodeProfile(
        node_id=node_id, hostname="spark", address="10.0.0.1",
        device_class=DeviceClass.GB10, gpu_name="NVIDIA GB10", gpu_count=1,
        total_memory=128 * 1024**3, addressable_memory=110 * 1024**3,
        memory_bandwidth_gbps=273.0, compute_capability="12.1",
        driver_version="580.173.02",
    )


def test_a_flapping_probe_records_nothing_and_a_wedged_one_records_once(monkeypatch):
    """The rule that makes a 1 Hz event source safe.

    `events` is the one raw table retention never evicts, so an un-hysteresised
    edge on a wedged nvidia-smi writes 86,400 rows a day forever. Three
    consecutive misses in, one success out -- the same asymmetry
    Registry.record_health uses. A probe that genuinely alternates never
    reaches three and so never fires at all, which is the case that would
    otherwise be noisiest.
    """
    import control_plane.cluster.registry.agent as agent_mod
    from control_plane.cluster.registry.agent import NodeAgent
    from control_plane.cluster.registry.telemetry import TelemetrySample

    def run(pattern):
        sink = _Recorder()
        agent = NodeAgent(profile=_gb10_profile(), sink=sink)
        remaining = list(pattern)

        async def fake_read(profile, now=None, note=None, **kw):
            if not remaining.pop(0):
                if note:
                    note("timeout")
                return None
            return TelemetrySample(
                ts=now or 0.0, memory_used=1, memory_total=2, power_watts=1.0,
                temperature_c=2.0, utilization_pct=3.0,
            )

        monkeypatch.setattr(agent_mod, "read_telemetry", fake_read)
        while remaining:
            asyncio.run(agent.sample_once())
        return sink.types()

    assert run([True, False, True, False, True, False, True]) == [], (
        "an alternating probe never reaches three consecutive misses"
    )
    assert run([True] + [False] * 6 + [True, True]) == [
        "probe_degraded",
        "probe_recovered",
    ], "a wedged probe says so once, and says once when it comes back"
    assert run([True] * 4) == [], "a healthy probe is silent"
