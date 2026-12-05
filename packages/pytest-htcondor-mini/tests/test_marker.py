"""Tests that use the pool's fixtures get the ``htcondor_mini`` marker.

Checked in a separate pytest process, with the bindings blocked so nothing in it
needs Docker: tests that are deselected never request the pool.
"""

import pytest

BLOCK_HTCONDOR = "import sys\nsys.modules['htcondor2'] = None\n"

TESTS = """
import pytest

@pytest.fixture
def via_pool(htcondor_mini_pool):  # gets the pool through another fixture
    return htcondor_mini_pool

@pytest.fixture
def unrelated():
    return 1

def test_plain(unrelated):
    pass

def test_pool(htcondor_mini_pool):
    pass

def test_mini(htcondor_mini):
    pass

def test_schedd(schedd):
    pass

def test_collector(collector):
    pass

def test_indirect(via_pool):
    pass
"""


@pytest.fixture
def pool_tests(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeconftest(BLOCK_HTCONDOR)
    pytester.makepyfile(TESTS)
    return pytester


def test_deselect_pool_tests(pool_tests: pytest.Pytester) -> None:
    # --strict-markers: the marker is registered, so selecting by it is no error
    result = pool_tests.runpytest_subprocess(
        "--strict-markers", "-m", "not htcondor_mini"
    )
    assert result.ret == pytest.ExitCode.OK
    result.assert_outcomes(passed=1, deselected=5)


def test_select_pool_tests(pool_tests: pytest.Pytester) -> None:
    result = pool_tests.runpytest_subprocess(
        "--strict-markers", "-m", "htcondor_mini", "--htcondor-mini-skip-unavailable"
    )
    result.assert_outcomes(skipped=5, deselected=1)


def test_marker_is_documented(pytester: pytest.Pytester) -> None:
    result = pytester.runpytest_subprocess("--markers")
    result.stdout.fnmatch_lines(
        ["@pytest.mark.htcondor_mini: uses the htcondor/mini pool*"]
    )
