"""Persisted evidence reaches plan responses without crossing hardware boundaries."""

import dataclasses
from types import SimpleNamespace

import pytest

from backend.models.bench import measurements
from backend.models.resolver import support
from tests.unit.test_spec_measure import _record
from tests.unit.test_speculative import _client, _plan_body


@pytest.mark.parametrize("gpu_name,matched", [("NVIDIA GB10", True), ("other GPU", False)])
def test_plan_cites_only_evidence_for_its_serving_hardware(tmp_path, monkeypatch, gpu_name, matched):
    monkeypatch.setattr(measurements, "records_dir", lambda: tmp_path / "spec")
    monkeypatch.setattr(measurements, "decode_records_dir", lambda: tmp_path / "decode")
    version = "measured-runtime"
    monkeypatch.setattr(support, "probed", lambda runtime: SimpleNamespace(version=version))
    model_id = _plan_body()["model_id"]
    speculative = _record(
        model_id=model_id, gpu_name=gpu_name, runtime_version=version, measured_at=1.0,
    )
    measurements.save(speculative)
    measurements.save(dataclasses.replace(speculative, workload="prose", measured_at=2.0))
    measurements.save(dataclasses.replace(speculative, runtime_version="different-runtime"))
    decode = measurements.DecodeRecord(
        model_id=model_id, gpu_name=gpu_name, memory_bandwidth_gbps=273.0,
        runtime_version=version, context_band=8192, concurrency_band=1,
        decode_tps=42.0, tokens=420.0, decode_seconds=10.0, requests=5.0,
        predicted_tps=21.0, measured_at=1.0,
    )
    measurements.save_decode(decode)
    measurements.save_decode(dataclasses.replace(
        decode, context_band=1024, decode_tps=99.0, measured_at=2.0,
    ))

    with _client() as client:
        reply = client.post("/api/plan", json=_plan_body(context=8192))

    assert reply.status_code == 200
    body = reply.json()
    ngram = next(option for option in body["speculative_options"] if option["method"] == "ngram")
    if not matched:
        assert ngram["measured"] == []
        assert body["measured_decode"] is None
        return
    assert [record["workload"] for record in ngram["measured"]] == ["prose", "code_edit"]
    assert all(record["runtime_version"] == version for record in ngram["measured"])
    assert all("accept_cumulative" not in record for record in ngram["measured"])
    assert body["measured_decode"] == {
        "decode_tps": decode.decode_tps,
        "context_band": decode.context_band,
        "concurrency_band": decode.concurrency_band,
        "requests": decode.requests,
        "measured_at": decode.measured_at,
        "predicted_tps": decode.predicted_tps,
    }
