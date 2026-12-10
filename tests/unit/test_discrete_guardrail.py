"""A discrete card is planned to 98% (`contracts.DISCRETE_GUARDRAIL`), watched
against its own total, and stops admitting at its own line -- and a GB10 does
none of that differently than before."""
import pytest

from backend.models.fit import FitCalculator
from tests import fixtures as fx
from tests.fixtures import LLAMA_3_3_70B, QWEN3_30B_A3B, SPARK_01, WS_3090
from tests.unit.test_fit import request


def test_a_discrete_card_is_planned_to_98_and_a_spark_stays_at_90():
    """VRAM nothing else lives in loses 2%; GB10's pool, shared with the OS, 10%."""
    from backend.contracts import DEFAULT_GUARDRAIL, DISCRETE_GUARDRAIL
    from backend.models.deploy.events import memory_fractions
    assert (DEFAULT_GUARDRAIL, DISCRETE_GUARDRAIL) == (0.90, 0.98)
    assert WS_3090.usable_memory() == int(WS_3090.addressable_memory * 0.98)
    assert SPARK_01.usable_memory() == int(SPARK_01.addressable_memory * 0.90)
    assert WS_3090.usable_memory(0.5) == int(WS_3090.addressable_memory * 0.5)  # explicit wins
    assert memory_fractions(WS_3090) == (0.99, 0.995)
    assert memory_fractions(SPARK_01) == (0.90, 0.95)


def test_a_discrete_card_is_watched_against_its_own_total():
    """nvidia-smi's used counts the driver's reservation; addressable_memory
    leaves 1% out. Dividing one by the other read an RTX 5090 at 98.3% as
    99.3% -- a warning, 53 MiB short of the gateway refusing traffic."""
    from types import SimpleNamespace
    from backend.models.deploy.events import memory_fraction, memory_fractions
    mib = 1 << 20
    card = SimpleNamespace(device_class=WS_3090.device_class,
                           addressable_memory=int(32607 * mib * 0.99))
    state = SimpleNamespace(profile=card, memory_used=32068 * mib, memory_total=32607 * mib)
    warn, _critical = memory_fractions(card)
    assert memory_fraction(state) == 32068 / 32607 < warn
    # A unified pool is still read against what the GPU can reach (M-13).
    spark = SimpleNamespace(profile=SPARK_01, memory_used=SPARK_01.addressable_memory // 2,
                            memory_total=SPARK_01.addressable_memory * 2)
    assert memory_fraction(spark) == 0.5


# -- GB10 is unchanged by the discrete guardrail -------------------------------------


@pytest.mark.parametrize("shape,context,seqs,plan", [
    (QWEN3_30B_A3B, 4096, 8, None),
    (LLAMA_3_3_70B, 32768, 16, None),
    (QWEN3_30B_A3B, 131072, 4, None),
])
def test_a_unified_node_is_budgeted_exactly_as_before(shape, context, seqs, plan):
    """The discrete guardrail must not move a GB10 by a byte: no guardrail
    now means "this node's own", and a Spark's own is the 90% it always was."""
    from backend.contracts import DEFAULT_GUARDRAIL
    from backend.models.deploy.utilization import utilization_for
    from backend.models.deploy.events import memory_fractions
    req = request(shape, context, seqs, plan=plan)
    before = FitCalculator(guardrail=DEFAULT_GUARDRAIL).check(req, [SPARK_01])
    now = FitCalculator().check(req, [SPARK_01])
    assert now == before
    assert SPARK_01.usable_memory() == SPARK_01.usable_memory(DEFAULT_GUARDRAIL)
    assert SPARK_01.rank_memory() == SPARK_01.rank_memory(DEFAULT_GUARDRAIL)
    assert memory_fractions(SPARK_01) == (0.90, 0.95)
    total = SPARK_01.addressable_memory
    assert utilization_for(needed_bytes=total, device_total_bytes=total) == DEFAULT_GUARDRAIL


def test_is_discrete_reads_the_enum_the_wire_string_and_nothing_else():
    from types import SimpleNamespace
    from backend.contracts import DeviceClass, is_discrete
    assert is_discrete(WS_3090) and not is_discrete(SPARK_01)
    assert is_discrete(SimpleNamespace(device_class="discrete"))
    assert not is_discrete(SimpleNamespace(device_class=DeviceClass.CPU))
    assert not is_discrete(SimpleNamespace())
    assert not is_discrete(None)


# -- where a discrete card stops admitting -------------------------------------------


def _critical(settings_pct, profile):
    from backend.serving.gateway.admission import AdmissionController
    from backend.serving.gateway.settings import GatewaySettings
    gate = AdmissionController(registry=None, fit=None, deployments=None,
                               settings=GatewaySettings(critical_memory_pct=settings_pct))
    return gate._critical_fraction(profile)


def test_a_discrete_card_moves_the_shipped_critical_line_with_its_plan():
    """Planned to 98%, a card held at 95% would refuse every model sized to it."""
    from backend.models.deploy.events import MEMORY_CRITICAL_FRACTION
    from backend.serving.gateway.settings import GatewaySettings
    # The admission default and the watch's default are one number, which is
    # what lets the gate tell "shipped" from "chosen".
    assert GatewaySettings().critical_memory_pct == MEMORY_CRITICAL_FRACTION
    assert _critical(MEMORY_CRITICAL_FRACTION, fx.WS_3090) == 0.995
    assert _critical(MEMORY_CRITICAL_FRACTION, fx.SPARK_01) == MEMORY_CRITICAL_FRACTION


def test_an_operators_critical_line_wins_in_both_directions():
    assert _critical(0.90, fx.WS_3090) == 0.90  # stricter than the discrete line
    assert _critical(0.999, fx.WS_3090) == 0.999  # looser
    assert _critical(0.90, fx.SPARK_01) == 0.90
