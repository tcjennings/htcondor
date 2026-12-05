"""The pool's HTCondor config is applied per module, without leaking either way.

Runs in a separate pytest process: modules run in file order, so a module that
doesn't use the pool runs between two that do.
"""

from __future__ import annotations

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
    htcondor_mini_pool: MiniPool,  # skip like the pool tests without htcondor2/Docker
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
