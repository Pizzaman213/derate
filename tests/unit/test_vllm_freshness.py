"""The vLLM base-image pin: the two Dockerfiles agree, and the checker is honest."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "vllm_freshness", ROOT / ".github" / "scripts" / "vllm_freshness.py"
)
vf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vf)

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
IMAGE = "ghcr.io/spark-arena/dgx-vllm-eugr-nightly:latest"


def _dockerfile(digest: str | None) -> str:
    base = "ARG BASE=%s@%s\n" % (IMAGE, digest) if digest else "ARG BASE=%s\n" % IMAGE
    return "# comment\n" + base + "FROM ${BASE}\n"


def _root(tmp_path, audio, tts):
    (tmp_path / "docker").mkdir()
    (tmp_path / "docker" / "audio.Dockerfile").write_text(_dockerfile(audio))
    (tmp_path / "docker" / "tts.Dockerfile").write_text(_dockerfile(tts))
    return tmp_path


def test_the_two_real_dockerfiles_pin_the_same_base():
    """The PR check the Dockerfiles ask for in prose: 'bump the two together'."""
    pins = vf.read_pins(ROOT)
    assert vf.consistency_problems(pins) == []
    audio, tts = pins["docker/audio.Dockerfile"], pins["docker/tts.Dockerfile"]
    assert audio == tts
    assert audio[0].startswith("ghcr.io/spark-arena/dgx-vllm-eugr-nightly")


def test_a_disagreement_or_a_missing_digest_is_named():
    pins = {"a": (IMAGE, DIGEST_A), "b": (IMAGE, DIGEST_B)}
    assert "bump them together" in vf.consistency_problems(pins)[0]
    assert "no `ARG BASE" in vf.consistency_problems({"a": None})[0]


def test_an_unpinned_base_is_not_a_pin():
    assert vf.parse_pin(_dockerfile(None)) is None
    assert vf.parse_pin(_dockerfile(DIGEST_A)) == (IMAGE, DIGEST_A)


@pytest.mark.parametrize(
    ("audio", "tts", "registry", "code"),
    [
        (DIGEST_A, DIGEST_A, DIGEST_A, 0),  # up to date
        (DIGEST_A, DIGEST_A, DIGEST_B, 1),  # registry moved on
        (DIGEST_A, DIGEST_B, DIGEST_A, 2),  # pins disagree
        (DIGEST_A, DIGEST_A, None, 2),  # registry unreadable
    ],
)
def test_exit_codes(tmp_path, capsys, audio, tts, registry, code):
    root = _root(tmp_path, audio, tts)
    got = vf.main([], root=root, fetch_digest=lambda image: registry, fetch_pypi=lambda: "0.99.0")
    assert got == code


def test_consistency_only_never_touches_the_network(tmp_path):
    def boom(*a):
        raise AssertionError("network used")

    root = _root(tmp_path, DIGEST_A, DIGEST_A)
    assert vf.main(["--consistency-only"], root=root, fetch_digest=boom, fetch_pypi=boom) == 0


def test_the_report_names_both_digests_and_says_how_to_bump(tmp_path):
    out = tmp_path / "r.md"
    root = _root(tmp_path, DIGEST_A, DIGEST_A)
    vf.main(["--report", str(out)], root=root, fetch_digest=lambda i: DIGEST_B, fetch_pypi=lambda: "0.99.0")
    text = out.read_text()
    assert DIGEST_A in text and DIGEST_B in text and "docker/README.md" in text
    assert "0.99.0" in text


def test_an_image_reference_that_looks_like_a_docker_option_is_not_a_pin():
    """The reference is handed to `docker buildx imagetools inspect` as an
    argument; one starting with '-' would be read as a flag."""
    assert vf.parse_pin("ARG BASE=--format@%s\n" % DIGEST_A) is None


def test_a_crash_in_the_script_is_exit_2_not_exit_1(tmp_path):
    """1 means 'the registry moved on' and opens an issue; a crash must not."""
    root = _root(tmp_path, DIGEST_A, DIGEST_A)

    def boom(image):
        raise RuntimeError("docker exploded")

    assert vf.main([], root=root, fetch_digest=boom, fetch_pypi=lambda: None) == 2
