"""Without importable HTCondor bindings, pool tests skip and others still run.

Checked in a separate pytest process so the import can be blocked.
"""

import pytest

# Runs before any test; makes `import htcondor2` raise ImportError.
BLOCK_HTCONDOR = "import sys\nsys.modules['htcondor2'] = None\n"


def test_pool_tests_skip_without_htcondor(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(BLOCK_HTCONDOR)
    pytester.makepyfile(
        """
        def test_plain():
            pass

        def test_pool(htcondor_mini):
            pass

        def test_schedd(schedd):
            pass

        def test_collector(collector):
            pass
        """
    )
    result = pytester.runpytest_subprocess("-rs")
    assert result.ret == pytest.ExitCode.OK
    result.assert_outcomes(passed=1, skipped=3)
    result.stdout.fnmatch_lines(["*SKIPPED*HTCondor Python bindings not importable*"])
