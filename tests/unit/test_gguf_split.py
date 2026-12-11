"""A GGUF split by llama.cpp is one model across several files.

Measuring only the named file priced unsloth's 1-bit Qwen4-35B-A3B at
9.07 GiB, its first file, against 19.8 GiB for the model -- its per-layer
table is all of the second -- and the launch downloaded only that file, from
which llama.cpp cannot load a split model at all.
"""

from __future__ import annotations

from pathlib import Path

import os

import pytest

from backend.models.resolver import MetadataUnavailable, ModelNotFound, ModelResolver, ShapeCache
from backend.models.resolver.gguf_names import shard_names
from tests.unit.resolver_fixtures import FilesRangeClient, write_gguf


#: The shape of unsloth's Qwen4-35B-A3B UD-IQ1_S: llama.cpp's split puts the
#: whole model in part 1 and the 20B-parameter per-layer table alone in part 2,
#: whose header carries nothing but the three split keys.
_SPLIT = ("q4/toy-IQ1_S-00001-of-00002.gguf", "q4/toy-IQ1_S-00002-of-00002.gguf")
_PART_1_TENSORS = [("token_embd.weight", (64, 32), 1), ("blk.0.attn_q.weight", (64, 64), 1)]
_PART_2_TENSORS = [("per_layer_token_embd.weight", (64, 1024), 1)]
_ALL_PARAMS = 64 * 32 + 64 * 64 + 64 * 1024


def _split_files(directory: Path, tensors_count: int | None = 3, count=2) -> dict[str, bytes]:
    config = {
        "general.architecture": "llama",
        "general.file_type": 1,
        "llama.block_count": 1,
        "llama.embedding_length": 64,
        "llama.attention.head_count": 4,
        "llama.attention.head_count_kv": 4,
        "llama.vocab_size": 32,
    }
    split = {"split.count": count, **({} if tensors_count is None else {"split.tensors.count": tensors_count})}
    files = {}
    for index, (name, metadata, tensors) in enumerate((
        (_SPLIT[0], {**config, "split.no": 0, **split}, _PART_1_TENSORS),
        (_SPLIT[1], {"split.no": 1, **split}, _PART_2_TENSORS),
    )):
        path = directory / Path(name).name
        write_gguf(path, metadata, tensors)
        files[name] = path.read_bytes()
    return files


class TestSplitGGUF:
    @pytest.fixture(autouse=True)
    def _local_models_here(self, tmp_path, monkeypatch):
        """Local models are read only from allowed roots; this test's folder is one."""
        monkeypatch.setenv("DERATE_MODEL_DIRS", str(tmp_path))

    @pytest.mark.parametrize("named", _SPLIT)
    def test_a_remote_split_is_measured_across_every_file(self, tmp_path, named):
        client = FilesRangeClient(_split_files(tmp_path))
        res = ModelResolver(client=client, cache=ShapeCache(directory=tmp_path / "c")).resolve_gguf_full(
            f"hf://someone/repo/{named}")
        assert res.shape.total_params == _ALL_PARAMS
        assert res.weight_bytes == _ALL_PARAMS * 2  # F16
        assert res.shape.hidden_size == 64 and res.architectures == ("llama",)

    def test_a_local_split_is_measured_across_every_file(self, tmp_path):
        _split_files(tmp_path)
        res = ModelResolver(cache=ShapeCache(directory=tmp_path / "c")).resolve_gguf_full(
            str(tmp_path / Path(_SPLIT[1]).name))
        assert res.weight_bytes == _ALL_PARAMS * 2

    def test_a_missing_part_is_refused_not_priced_as_less(self, tmp_path):
        _split_files(tmp_path)
        (tmp_path / Path(_SPLIT[1]).name).unlink()
        with pytest.raises(ModelNotFound, match="00002-of-00002"):
            ModelResolver(cache=ShapeCache(directory=tmp_path / "c")).resolve_gguf_full(
                str(tmp_path / Path(_SPLIT[0]).name))

    def test_parts_that_do_not_add_up_are_refused(self, tmp_path):
        client = FilesRangeClient(_split_files(tmp_path, tensors_count=4))
        with pytest.raises(MetadataUnavailable, match="3 of the 4 tensors"):
            ModelResolver(client=client, cache=ShapeCache(directory=tmp_path / "c")).resolve_gguf_full(
                f"hf://someone/repo/{_SPLIT[0]}")

    def _hub(self, tmp_path, **kwargs):
        client = FilesRangeClient(_split_files(tmp_path, **kwargs))
        return ModelResolver(client=client, cache=ShapeCache(directory=tmp_path / "c"))

    def test_the_hf_cache_layout_is_measured(self, tmp_path):
        """snapshots/<rev>/ holds symlinks into blobs/, where the names are
        hashes: the parts are found beside the name as given, not its target."""
        blobs, snap = tmp_path / "blobs", tmp_path / "snapshots" / "rev" / "q4"
        blobs.mkdir(parents=True)
        snap.mkdir(parents=True)
        for index, data in enumerate(_split_files(tmp_path).values()):
            (blobs / f"sha{index}").write_bytes(data)
            os.symlink(blobs / f"sha{index}", snap / Path(_SPLIT[index]).name)
        res = ModelResolver(cache=ShapeCache(directory=tmp_path / "c")).resolve_gguf_full(
            str(snap / Path(_SPLIT[0]).name))
        assert res.weight_bytes == _ALL_PARAMS * 2

    def test_a_part_outside_the_model_roots_is_refused(self, tmp_path, monkeypatch):
        """Every part is confined as the named file is; a symlinked part that
        points out of the allowed roots is not read."""
        inside, outside = tmp_path / "models", tmp_path / "elsewhere"
        inside.mkdir()
        outside.mkdir()
        files = _split_files(outside)
        (inside / Path(_SPLIT[0]).name).write_bytes(files[_SPLIT[0]])
        os.symlink(outside / Path(_SPLIT[1]).name, inside / Path(_SPLIT[1]).name)
        monkeypatch.setenv("DERATE_MODEL_DIRS", str(inside))
        with pytest.raises(ModelNotFound, match="read only from"):
            ModelResolver(cache=ShapeCache(directory=tmp_path / "c")).resolve_gguf_full(
                str(inside / Path(_SPLIT[0]).name))

    def test_a_part_name_on_a_file_that_is_not_split_is_refused(self, tmp_path):
        """Otherwise the named file is priced and part 1 is what -m serves."""
        with pytest.raises(MetadataUnavailable, match="declares no split"):
            self._hub(tmp_path, count=1).resolve_gguf_full(f"hf://someone/repo/{_SPLIT[1]}")

    @pytest.mark.parametrize("count, says", [(3, "numbers 2"), (2, "does not number")])
    def test_a_name_that_disagrees_with_the_header_says_how(self, tmp_path, count, says):
        files = _split_files(tmp_path, count=count)
        if says.startswith("does"):
            files = {"q4/toy.gguf": files[_SPLIT[0]]}
        client = FilesRangeClient(files)
        with pytest.raises(MetadataUnavailable, match=says):
            ModelResolver(client=client, cache=ShapeCache(directory=tmp_path / "c")).resolve_gguf_full(
                f"hf://someone/repo/{next(iter(files))}")

    @pytest.mark.parametrize("count", ["x", ["2"], True])
    def test_a_split_count_that_is_not_a_count_is_refused(self, tmp_path, count):
        with pytest.raises(MetadataUnavailable, match="not a count"):
            self._hub(tmp_path, count=count).resolve_gguf_full(f"hf://someone/repo/{_SPLIT[0]}")

    def test_a_tensor_named_twice_is_refused(self, tmp_path):
        files = _split_files(tmp_path, tensors_count=None)
        part_2 = tmp_path / "dup.gguf"
        write_gguf(part_2, {"split.no": 1, "split.count": 2}, _PART_1_TENSORS[:1])
        files[_SPLIT[1]] = part_2.read_bytes()
        client = FilesRangeClient(files)
        with pytest.raises(MetadataUnavailable, match="twice"):
            ModelResolver(client=client, cache=ShapeCache(directory=tmp_path / "c")).resolve_gguf_full(
                f"hf://someone/repo/{_SPLIT[0]}")


@pytest.mark.parametrize("name, expected", [
    ("a/m-00002-of-00003.gguf", ["a/m-00001-of-00003.gguf", "a/m-00002-of-00003.gguf", "a/m-00003-of-00003.gguf"]),
    ("m-00001-OF-00002.gguf", ["m-00001-OF-00002.gguf", "m-00002-OF-00002.gguf"]),  # spelled as the hub spells it
    ("m-00001-of-00000.gguf", ["m-00001-of-00000.gguf"]),  # no such split: the file itself
    ("m-00003-of-00002.gguf", ["m-00003-of-00002.gguf"]),
    ("m.gguf", ["m.gguf"]),
])
def test_shard_names(name, expected):
    assert shard_names(name) == expected
