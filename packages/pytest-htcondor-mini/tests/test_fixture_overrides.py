"""Overriding ``htcondor_mini_mounts`` and ``htcondor_mini_env`` in a conftest.

Checked in a separate pytest process, which starts its own pool with the
overrides.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest
    from pytest_htcondor_mini import MiniPool

CONFTEST = """
from pathlib import Path

import pytest

@pytest.fixture(scope="session")
def htcondor_mini_mounts():
    return {Path(__file__).parent / "99-test": "/etc/condor/config.d/99-test"}

@pytest.fixture(scope="session")
def htcondor_mini_env():
    return {"_CONDOR_MINI_POOL_FROM_ENV": "from-env"}
"""

TESTS = """
def config_val(pool, name):
    result = pool.container.exec(["condor_config_val", name])
    assert result.exit_code == 0, result.output
    return result.output.decode().strip()

def test_overrides(htcondor_mini_pool):
    assert config_val(htcondor_mini_pool, "MINI_POOL_FROM_MOUNT") == "mounted"
    assert config_val(htcondor_mini_pool, "MINI_POOL_FROM_ENV") == "from-env"
"""


def test_fixture_overrides_reach_container(
    htcondor_mini_pool: MiniPool,  # needs htcondor2 and Docker, like the pool tests
    pytester: pytest.Pytester,
) -> None:
    pytester.makeconftest(CONFTEST)
    pytester.makepyfile(TESTS)
    (pytester.path / "99-test").write_text("MINI_POOL_FROM_MOUNT = mounted\n")
    result = pytester.runpytest_subprocess()
    result.assert_outcomes(passed=1)


def test_narrower_override_is_a_scope_mismatch(pytester: pytest.Pytester) -> None:
    # fails while setting up the pool, before it checks for Docker or htcondor2
    pytester.makeconftest(
        "import pytest\n\n@pytest.fixture\ndef htcondor_mini_env():\n    return {}\n"
    )
    pytester.makepyfile("def test_pool(htcondor_mini_pool):\n    pass\n")
    result = pytester.runpytest_subprocess()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*ScopeMismatch*"])
