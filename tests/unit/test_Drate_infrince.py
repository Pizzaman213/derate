"""The Drate_infrince engine conformance harness, hermetic mode, every run.

``python3 -m tests.Drate_infrince`` renders F1-F31 for every engine and holds
the result against ``tests/Drate_infrince_data/EXPECTED.json``. This file runs
that mode in-process the way ``test_model_corpus.py`` runs ``model_sweep``: a
FAIL cell fails the suite, drift in either direction fails the suite, and the
reporter itself is checked -- a mutated expectation must come back as a
regression naming the case, or the net has a hole in it.
"""

from __future__ import annotations

import copy
import json
import re

import pytest

from tests import Drate_infrince as harness
from tests.Drate_infrince_data import cases


@pytest.fixture(scope="module")
def table():
    rows, case_list, found = harness.hermetic(cases.ENGINES)
    return rows, case_list, found


def test_the_matrix_is_five_engines_by_thirty_one_cases(table):
    rows, case_list, _ = table
    assert tuple(rows) == cases.ENGINES == ("vllm", "sglang", "llamacpp", "tts", "ds4")
    assert [c.id for c in case_list] == [f"F{i}" for i in range(1, 32)]
    assert harness.columns(rows) == [c.id for c in case_list]


def test_no_cell_failed(table):
    rows, _, _ = table
    failed = [f"{e} {sid}: {c.detail}" for e, row in rows.items() for sid, c in row.items() if c.status == cases.FAIL]
    assert not failed, "\n" + "\n".join(failed)


def test_no_render_drifted_from_the_record(table):
    _, _, found = table
    assert not found, "\n" + found.render()


def test_a_skip_is_only_where_nothing_exists_yet(table):
    rows, _, _ = table
    skipped = {(e, sid.split("/")[0]) for e, row in rows.items() for sid, c in row.items() if c.status == cases.SKIP}
    allowed = {"F22", "F25", "F31"}
    assert {col for _, col in skipped} <= allowed, skipped
    for engine, col in skipped:
        detail = rows[engine][col].detail
        assert detail.startswith(("no captured log", "not built yet", f"{engine} has no")), (engine, col, detail)


def test_refused_is_never_folded_into_pass():
    mixed = {"a": cases.Cell(cases.PASS), "b": cases.Cell(cases.REFUSED, "no")}
    assert harness.fold(mixed) == "MIXED"
    assert harness.fold({"a": cases.Cell(cases.REFUSED, "no")}) == cases.REFUSED
    assert harness.fold({"a": cases.Cell(cases.PASS), "b": cases.Cell(cases.SKIP, "x")}) == cases.SKIP
    assert harness.fold({"a": cases.Cell(cases.REFUSED, "no"), "b": cases.Cell(cases.FAIL, "x")}) == cases.FAIL


def test_every_recorded_cell_has_an_expectation_and_nothing_else_does(table):
    rows, _, _ = table
    expected = json.loads(cases.EXPECTED.read_text())
    assert expected == harness.records_of(rows)


class TestTheDriftReporter:
    """Editing one expected argv must come back as a regression naming the case."""

    def test_a_changed_argv_is_a_regression(self):
        expected = copy.deepcopy(json.loads(cases.EXPECTED.read_text()))
        expected["vllm"]["F1"]["argv"][-1] = "--something-else"
        _, _, found = harness.hermetic(("vllm",), expected=expected)
        assert len(found.regressions) == 1 and not found.improvements
        assert found.regressions[0].startswith("vllm F1: argv changed")
        assert "REGRESSION" in found.render()

    def test_a_refusal_that_now_renders_is_an_improvement(self):
        expected = copy.deepcopy(json.loads(cases.EXPECTED.read_text()))
        expected["vllm"]["F1"]["refusal"] = "it used to be refused"
        _, _, found = harness.hermetic(("vllm",), expected=expected)
        assert [r[:13] for r in found.improvements] == ["vllm F1: was "] and not found.regressions

    def test_a_render_that_is_now_refused_is_a_regression(self):
        expected = copy.deepcopy(json.loads(cases.EXPECTED.read_text()))
        expected["sglang"]["F7"]["refusal"] = None
        _, _, found = harness.hermetic(("sglang",), expected=expected)
        assert any(r.startswith("sglang F7: rendered before, now refused") for r in found.regressions)

    def test_a_missing_entry_and_a_stale_entry_are_both_regressions(self):
        expected = copy.deepcopy(json.loads(cases.EXPECTED.read_text()))
        del expected["tts"]["F2"]
        expected["tts"]["F99"] = {"argv": [], "env_names": [], "refusal": None}
        rows, _, found = harness.hermetic(("tts",), expected=expected)
        assert rows["tts"]["F2"].status == cases.FAIL
        assert any(r.startswith("tts F2: no entry") for r in found.regressions)
        assert any(r.startswith("tts F99: in EXPECTED.json but no case") for r in found.regressions)


class TestTheCasesWorthNaming:
    """Facts the table records that are easy to lose quietly."""

    def test_llamacpp_renders_the_shared_context_pool(self, table):
        rows, _, _ = table
        argv = rows["llamacpp"]["F5"].record["argv"]
        assert argv[argv.index("--ctx-size") + 1] == "8192"

    def test_the_key_is_on_sglangs_command_line_and_nobody_elses(self, table):
        rows, _, _ = table
        for engine in cases.ENGINES:
            record = rows[engine]["F21"].record
            assert ("derate-rt_s3cretkey" in record["argv"]) == (engine == "sglang"), engine

    def test_rank_one_of_a_two_node_vllm_plan_is_headless(self, table):
        rows, _, _ = table
        assert "--headless" in rows["vllm"]["F4/tp2-r1"].record["argv"]
        assert "--headless" not in rows["vllm"]["F4/tp2-r0"].record["argv"]
        assert "--dist-init-addr" in rows["sglang"]["F4/tp2-r1"].record["argv"]

    def test_the_platform_table_covers_eight_machines(self):
        platforms = json.loads(cases.PLATFORMS.read_text())["platforms"]
        assert len(platforms) == 8
        assert cases.platform_refusal("llamacpp", *cases.platform_profile("pi")) is None
        assert cases.platform_refusal("vllm", *cases.platform_profile("pi")) is not None


def test_agents_from_reads_the_roster_the_registry_writes(tmp_path):
    """The live harness derives every agent's URL and token off
    ``registry.json`` and ``cluster.json`` in the coordinator's data dir. A
    roster-format change used to turn every agent cell into SKIP ("no agent
    token") rather than fail; here it fails. Both token shapes are covered:
    a member's own minted token, and the legacy one derived from the cluster
    token for a member that has not re-joined since."""
    from backend.cluster.registry import identity, roster
    from backend.cluster.registry.serde import profile_to_dict
    from tests import fixtures as fx
    from tests.Drate_infrince_data import access

    ident = identity.load_or_create_identity(tmp_path)
    roster.save_roster(tmp_path, {
        "spark-01": {"profile": profile_to_dict(fx.SPARK_01), "agent_url": "http://192.168.11.13:18081",
                     "agent_token": "tok-minted-01"},
        "spark-02": {"profile": profile_to_dict(fx.SPARK_02), "agent_url": "http://192.168.11.14:18081/"},
        "spark-03": {"profile": profile_to_dict(fx.SPARK_02), "agent_url": ""},
    }, {})
    agents = access.agents_from(tmp_path)
    assert sorted(agents) == ["spark-01", "spark-02"]  # no URL, no agent
    assert (agents["spark-01"].url, agents["spark-01"].token) == ("http://192.168.11.13:18081", "tok-minted-01")
    assert agents["spark-02"].token == identity.agent_token(ident.token, "spark-02")
    assert access.agents_from(None) == {} and access.agents_from(tmp_path / "nowhere") == {}


def test_image_mode_without_a_coordinator_exits_one_like_live(monkeypatch, capsys):
    """A pre-pin check that reached no coordinator checked nothing; it used
    to print a SKIP row per engine and exit 0."""
    from tests.Drate_infrince_data import access

    def refuse(origin):
        raise access.LiveError(f"{origin} did not answer GET /api/auth/state")

    monkeypatch.setattr(access, "sign_in", refuse)
    assert harness.main(["--image", "x/y:1", "--origin", "http://127.0.0.1:1"]) == 1
    assert harness.main(["--live", "--origin", "http://127.0.0.1:1"]) == 1
    err = capsys.readouterr().err
    assert "image: http://127.0.0.1:1 did not answer GET /api/auth/state" in err
    assert "live: http://127.0.0.1:1 did not answer GET /api/auth/state" in err


def test_an_unwritable_json_path_is_one_sentence_and_exit_one(tmp_path, capsys):
    missing = tmp_path / "no" / "such" / "dir" / "out.json"
    assert harness.main(["--engine", "llamacpp", "--json", str(missing)]) == 1
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1 and err[0].startswith(f"--json: cannot write {missing}:"), err
    assert not missing.exists()


#: A runtime key as an engine would echo it: sglang dumps ``server_args=`` with
#: ``api_key='...'``, vllm its env on some failures, and a captured log lands
#: in the repository. ``<redacted>`` is the one value allowed after the name.
_ECHOED_KEY = re.compile(
    r"(?i)(api[_-]?key|authorization|bearer|VLLM_API_KEY|SGLANG_API_KEY)\s*[=:]\s*['\"]?(?!<redacted>)[A-Za-z0-9_\-]{16,}"
)


def test_no_captured_engine_log_carries_a_runtime_key():
    """The fixtures are real engine output and an engine prints its own
    arguments; recapturing one by the README's instruction must not commit the
    key the launch ran with. ``engine_logs/README.md`` says to redact; this is
    what notices when somebody does not."""
    for path in sorted(cases.ENGINE_LOGS.glob("*.log")):
        hit = _ECHOED_KEY.search(path.read_text(errors="replace"))
        assert hit is None, f"{path.name}:{hit.group(0)[:40]!r} looks like an echoed runtime key"
