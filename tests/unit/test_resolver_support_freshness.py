"""The support verdict is never cached, and an image that arrives is asked.

On a fresh node the runtime image is not pulled until the first launch, and
`imageprobe.image_id` never pulls -- so the startup probe found nothing and the
hand-kept table answered. The shape cache then stored that answer inside every
resolution, and a sha-pinned entry never expires: the table's verdict lasted
for ever, even after the image (and its registry) arrived.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from backend.models.resolver import imageprobe, runtime_probe, support
from backend.models.resolver.cache import ShapeCache
from backend.models.resolver.imageprobe import ImageProbe
from backend.models.resolver.resolver import ModelResolver

DATA = Path(__file__).resolve().parents[1] / "resolver_data"
SHA = "b5c939de8f754692c1647ca79fbf85e8c1e70f8a"
ARCH = "NoSuchYetForCausalLM"  # in no static table; only a probed image knows it


@pytest.fixture(autouse=True)
def _no_probes_leak():
    support.clear_probes()
    yield
    support.clear_probes()


def _probe(*architectures, image_id="sha256:aaa"):
    return ImageProbe(
        runtime="vllm", image="img", image_id=image_id, version="0.28.0",
        architectures=frozenset(architectures),
    )


def _resolution(tmp_path):
    config = json.loads((DATA / "llama-3.3-70b.config.json").read_text())
    config["architectures"] = [ARCH]
    return ModelResolver(cache=ShapeCache(directory=tmp_path / "c")).resolve_config(config, "acme/new")


def test_a_pinned_entry_answers_with_the_verdict_of_now_not_of_when_stored(tmp_path):
    res = _resolution(tmp_path)
    assert not res.support.for_runtime("vllm").ok
    assert any(w.startswith("vllm: ") for w in res.warnings)

    cache = ShapeCache(directory=tmp_path / "c")
    cache.put("acme/new", SHA, None, res)
    support.record_probe(_probe("LlamaForCausalLM", ARCH))

    for hit in (
        cache.get("acme/new", SHA, None),                               # memory tier
        ShapeCache(directory=tmp_path / "c").get("acme/new", SHA, None),  # disk tier
    ):
        assert hit is not None and hit.from_cache
        assert hit.support.for_runtime("vllm").ok
        # The refusal line the table wrote is gone, not shown beside a yes.
        assert not any(w.startswith("vllm: ") for w in hit.warnings)


def test_the_verdict_is_not_written_to_disk(tmp_path):
    cache = ShapeCache(directory=tmp_path / "c")
    cache.put("acme/new", SHA, None, _resolution(tmp_path))
    (stored,) = (tmp_path / "c").glob("*.json")
    data = json.loads(stored.read_text())
    assert "support" not in data
    assert not any(w.startswith("vllm: ") for w in data["warnings"])


def test_a_refusal_that_appears_later_is_shown_too(tmp_path):
    support.record_probe(_probe("LlamaForCausalLM", ARCH))
    res = _resolution(tmp_path)
    assert res.support.for_runtime("vllm").ok
    cache = ShapeCache(directory=tmp_path / "c")
    cache.put("acme/new", SHA, None, res)
    support.clear_probes()
    support.record_probe(_probe("LlamaForCausalLM"))  # a newer image dropped it
    hit = ShapeCache(directory=tmp_path / "c").get("acme/new", SHA, None)
    assert not hit.support.for_runtime("vllm").ok
    assert any(w.startswith("vllm: ") for w in hit.warnings)


# -- the lazy re-probe -------------------------------------------------------


def _shape():
    from tests import fixtures as fx

    return fx.QWEN3_30B_A3B


class _Docker:
    """`image_id` and `probe`, with the image arriving when a test says."""

    def __init__(self):
        self.ident: str | None = None
        self.answers = True
        self.inspects = 0
        self.probes = 0

    def image_id(self, image, **kw):
        self.inspects += 1
        return self.ident

    def probe(self, runtime, image, **kw):
        self.probes += 1
        if self.ident is None or not self.answers:
            return None
        return _probe("LlamaForCausalLM", ARCH, image_id=self.ident)


@pytest.fixture
def docker(monkeypatch):
    fake = _Docker()
    monkeypatch.setattr(imageprobe, "image_id", fake.image_id)
    monkeypatch.setattr(imageprobe, "probe", fake.probe)
    return fake


def _wait_idle(resolver, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if resolver.probe.idle():
            return True
        time.sleep(0.01)
    return False


def _age(resolver):
    resolver.probe.started_at -= runtime_probe.REPROBE_AFTER_S + 1


def test_an_image_pulled_after_startup_is_probed_on_a_later_read(tmp_path, docker):
    resolver = ModelResolver(
        cache=ShapeCache(directory=tmp_path / "c"), runtime_images={"vllm": "img"}
    )
    resolver.start()
    assert _wait_idle(resolver)
    assert support.probed("vllm") is None  # nothing here yet: the table answers

    docker.ident = "sha256:bbb"  # the first launch pulled it
    resolver.support_verdict(_shape())  # a read of the verdict is what asks
    assert _wait_idle(resolver)
    assert support.probed("vllm") is None, "asked again inside the back-off"

    _age(resolver)
    resolver._maybe_reprobe()
    assert _wait_idle(resolver)
    assert support.probed("vllm") is not None
    assert support.build_verdict((ARCH,), "bf16").for_runtime("vllm").ok


def test_an_image_that_was_here_and_would_not_answer_is_not_rerun(tmp_path, docker):
    docker.ident = "sha256:ccc"
    docker.answers = False
    resolver = ModelResolver(
        cache=ShapeCache(directory=tmp_path / "c"), runtime_images={"vllm": "img"}
    )
    resolver.start()
    assert _wait_idle(resolver)
    assert docker.probes == 1

    _age(resolver)
    resolver._maybe_reprobe()
    assert _wait_idle(resolver)
    assert docker.probes == 1  # same image id: a container start for the same answer

    docker.ident = "sha256:ddd"  # a new image under the tag is a new question
    docker.answers = True
    _age(resolver)
    resolver._maybe_reprobe()
    assert _wait_idle(resolver)
    assert docker.probes == 2 and support.probed("vllm") is not None


def test_no_images_means_no_reprobe(tmp_path, docker):
    resolver = ModelResolver(cache=ShapeCache(directory=tmp_path / "c"))
    resolver._maybe_reprobe()
    assert docker.inspects == 0 and resolver.probe.idle()
