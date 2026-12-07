"""The pool's HTCondor config is applied per module, without leaking either way.

Runs in a separate pytest process: modules run in file order, so a module that
doesn't use the pool runs between two that do.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest
    from pytest_htcondor_mini import MiniPool

POOL_TEST = """
import os
import htcondor2

def test_pool(htcondor_mini):
    assert os.environ["CONDOR_CONFIG"] == "ONLY_ENV"
    assert "_CONDOR_ISOLATION_MARKER" not in os.environ
    assert htcondor2.param.get("ISOLATION_MARKER") is None
    assert htcondor2.param["COLLECTOR_HOST"] == f"127.0.0.1:{htcondor_mini.port}"
    assert htcondor2.Collector().query(htcondor2.AdTypes.Schedd, projection=["Name"])
"""

PLAIN_TEST = """
import os
import htcondor2

def test_plain():
    # the pool module before this one restored our environment and config
    assert os.environ["CONDOR_CONFIG"] == "/dev/null"
    assert os.environ["_CONDOR_ISOLATION_MARKER"] == "mine"
    assert htcondor2.param["ISOLATION_MARKER"] == "mine"
    # and an in-memory change here mustn't reach the pool module after this one
    htcondor2.param["COLLECTOR_HOST"] = "127.0.0.1:1"
"""


def test_config_does_not_leak_between_modules(
    htcondor_mini_pool: MiniPool,  # needs htcondor2 and Docker, like the pool tests
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Not ONLY_ENV (what the pool uses). Also what htcondor2 itself sets when
    # imported without a config, so the import doesn't change it.
    monkeypatch.setenv("CONDOR_CONFIG", "/dev/null")
    monkeypatch.setenv("_CONDOR_ISOLATION_MARKER", "mine")
    pytester.makepyfile(
        test_a_pool=POOL_TEST, test_b_plain=PLAIN_TEST, test_c_pool=POOL_TEST
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=3)


POOL_ONLY_TEST = """
def test_pool_only(htcondor_mini_pool):
    assert htcondor_mini_pool.port
"""

FIRST_IMPORT_TEST = """
def test_first_import():
    # htcondor2's first import in this process: it must read the user's config
    # file, not whatever the pool fixture used to check the bindings.
    import htcondor2

    assert htcondor2.param["ISOLATION_MARKER"] == "from-file"
"""


def test_pool_fixture_leaves_first_import_alone(
    htcondor_mini_pool: MiniPool,  # needs htcondor2 and Docker, like the pool tests
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = pytester.path / "condor_config"
    config.write_text("ISOLATION_MARKER = from-file\n")
    monkeypatch.setenv("CONDOR_CONFIG", str(config))
    monkeypatch.delenv("_CONDOR_ISOLATION_MARKER", raising=False)
    pytester.makepyfile(
        test_a_pool_only=POOL_ONLY_TEST, test_b_first_import=FIRST_IMPORT_TEST
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=2)
