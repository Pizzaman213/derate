"""Qwen3.8-Flash-Next's hybrid checkpoint, and the shard layout it ships in.

Split from test_resolver.py, which is at its line budget. The fixtures come
from resolver_fixtures: `offline` resolves a corpus config with no hub behind
it, and `WeightIndexHarness._resolve` puts a fake weight index in front of one.
"""

from __future__ import annotations

import pytest

from backend.models.resolver.types import QuantSource
from tests.unit.resolver_fixtures import (  # noqa: F401 -- `resolver` is a fixture
    WeightIndexHarness,
    load_config,
    offline,
    resolver,
)


class TestShardLayout(WeightIndexHarness):
    """Which root files a runtime loads: all of them, less Mistral's duplicate."""

    def test_experts_in_their_own_files_are_counted(self, tmp_path):
        """RadixArk names its expert shards `layer-*`, not `model-*`.

        Only `model*` counted until this: 67.2 GB of a 135.2 GB checkpoint,
        and the fit gate charged half the memory the launch needed.
        """
        files = {
            "model-00001-of-00002.safetensors": 30_000_000_000,
            "model-00002-of-00002.safetensors": 37_000_000_000,
        }
        for layer in range(4):
            files[f"layer-{layer:05d}-experts-0000-0127.safetensors"] = 17_000_000_000
        res = self._resolve(
            tmp_path, "qwen3.8-flash-next-nvfp4", "RadixArk/Qwen3.8-Flash-Next-NVFP4",
            None, files,
        )
        assert res.weight_bytes is not None
        # Every root shard, less the MTP module's share (it is not loaded).
        assert res.weight_bytes > 0.95 * 135_000_000_000
        assert res.weight_bytes <= 135_000_000_000

    def test_consolidated_alone_is_the_checkpoint(self, tmp_path):
        """The duplicate rule drops `consolidated*` only beside a sharded set."""
        res = self._resolve(
            tmp_path, "llama-3.3-70b", "someone/consolidated-only", 7_248_023_552,
            {"consolidated.safetensors": 14_496_078_512},
        )
        assert res.weight_bytes == 14_496_078_512


    def test_the_weight_index_names_the_files(self, tmp_path):
        """gemma-2-2b-it keeps a whole duplicate beside its model-* set."""
        files = {
            "gemma-2-2b-it.safetensors": 5_228_717_488,
            "model-00001-of-00002.safetensors": 4_988_025_760,
            "model-00002-of-00002.safetensors": 240_691_728,
        }
        weight_map = {
            "model.embed_tokens.weight": "model-00001-of-00002.safetensors",
            "model.norm.weight": "model-00002-of-00002.safetensors",
        }
        res = self._resolve(
            tmp_path, "llama-3.3-70b", "someone/gemma-like", None, files,
            weight_map=weight_map,
        )
        assert res.weight_bytes == 4_988_025_760 + 240_691_728

    def test_without_an_index_a_lone_duplicate_or_adapter_is_not_a_shard(self, tmp_path):
        res = self._resolve(
            tmp_path, "llama-3.3-70b", "someone/no-index", None,
            {
                "model-00001-of-00002.safetensors": 4_000,
                "model-00002-of-00002.safetensors": 3_000,
                "gemma-2-2b-it.safetensors": 7_000,
                "adapter_model.safetensors": 900,
            },
        )
        assert res.weight_bytes == 7_000


class TestHybridQwen:
    """Qwen3.8-Flash-Next: linear attention, an n-gram table, a shared-embedding MTP head.

    Figures checked against `nvidia/Qwen3.8-Flash-Next-NVFP4`'s own shard
    headers: 179.98B parameters, of which 51.2B are the n-gram table, 2.6B the
    MTP module, 2.09B the 36 linear-attention blocks.
    """

    def test_the_ngram_table_is_loaded_and_not_read(self, resolver):
        res = offline(resolver, "qwen3.8-flash-next-nvfp4", "Qwen/Qwen3.8-Flash-Next")
        breakdown = res.param_breakdown
        assert breakdown["ngram_embedding"] == 51_200_000_000
        # In the memory figure...
        assert res.shape.total_params == pytest.approx(176.5e9, rel=0.02)
        # ...and out of the per-token read: Qwen publishes ~6B active.
        assert res.shape.active_params == pytest.approx(6.2e9, rel=0.1)
        assert res.shape.active_params < res.shape.total_params - 51_200_000_000

    def test_linear_attention_is_sized_by_its_own_heads(self, resolver):
        res = offline(resolver, "qwen3.8-flash-next-nvfp4", "Qwen/Qwen3.8-Flash-Next")
        # 36 Gated DeltaNet blocks (2.09B measured) plus 12 full-attention ones.
        assert res.param_breakdown["attention"] == pytest.approx(2.6e9, rel=0.1)
        assert res.shape.cache_layout[0] == ("state", 36, 0, 0, 0, 3_207_168)
        assert not any("names no window size" in w for w in res.warnings)

    def test_mtp_is_detected_from_the_qwen_key_without_its_own_embeddings(
        self, resolver
    ):
        config = load_config("qwen3.8-flash-next-nvfp4")
        assert "num_nextn_predict_layers" not in config.get("text_config", config)
        res = offline(resolver, "qwen3.8-flash-next-nvfp4", "Qwen/Qwen3.8-Flash-Next")
        # 2.61B in the headers; a dedicated embedding and head would add 1.27B.
        assert res.param_breakdown["mtp"] == pytest.approx(2.6e9, rel=0.05)
        mtp = [o for o in res.speculators if o.method.value == "mtp"]
        assert mtp and mtp[0].declared_by == "mtp_num_hidden_layers"

    def test_modelopt_mixed_precision_is_read_per_layer(self, resolver):
        """nvidia's build declares MIXED_PRECISION; it used to fall to bf16."""
        config = load_config("qwen3.8-flash-next-nvfp4")
        layers = {
            f"model.language_model.layers.{i}.mlp.experts": {
                "quant_algo": "NVFP4", "group_size": 16,
            }
            for i in range(48)
        }
        layers["model.language_model.layers.1.ple.ple_embedding.ngram_embedding"] = {
            "quant_algo": "FP8",
        }
        config["quantization_config"] = {
            "quant_method": "modelopt",
            "quant_algo": "MIXED_PRECISION",
            "quantized_layers": layers,
        }
        res = resolver.resolve_config(config, "nvidia/Qwen3.8-Flash-Next-NVFP4")
        assert res.shape.dtype == "nvfp4"
        assert res.quant_source is QuantSource.QUANT_CONFIG
        assert any("mixed precision" in w for w in res.warnings)

    def test_the_sidecar_declares_mixed_precision_the_same_way(self):
        """A build that states MIXED_PRECISION only in hf_quant_config.json."""
        from backend.models.resolver import quant_detect

        config = load_config("qwen3.8-flash-next-nvfp4")
        config.pop("quantization_config", None)
        config.get("text_config", config).pop("quantization_config", None)
        sidecar = {
            "quantization": {
                "quant_algo": "MIXED_PRECISION",
                "quantized_layers": {
                    "model.language_model.layers.0.mlp.experts": {"quant_algo": "NVFP4"},
                    "model.language_model.layers.1.mlp.experts": {"quant_algo": "NVFP4"},
                    "mtp.layers.0.mlp.experts": {"quant_algo": "FP8"},
                },
            }
        }
        key, source, warnings = quant_detect.detect(
            config, "someone/qwen38-sidecar-only", hf_quant_config=sidecar
        )
        assert key == "nvfp4"
        assert source is QuantSource.HF_QUANT_CONFIG
        assert any("mixed precision" in w for w in warnings)

    def test_a_declared_mtp_key_without_mtp_tensors_is_no_mtp(self, tmp_path):
        """Fine-tunes keep `mtp_num_hidden_layers` and drop the module (Fara1.5-9B)."""
        harness = TestShardLayout()
        files = {"model-00001-of-00001.safetensors": 135_000_000_000}
        weight_map = {"model.language_model.embed_tokens.weight": "model-00001-of-00001.safetensors"}
        res = harness._resolve(
            tmp_path, "qwen3.8-flash-next-nvfp4", "someone/qwen38-finetune", None,
            files, weight_map=weight_map,
        )
        assert res.param_breakdown["mtp"] == 0
        assert not any(o.method.value == "mtp" for o in res.speculators)
        # Nothing was shaved off the measured bytes for a module that is not there.
        assert res.weight_bytes == 135_000_000_000
        assert any("no mtp.* tensors" in w for w in res.warnings)
