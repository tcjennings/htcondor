"""The fixtures come only from the plugin module, not from importing the package.

Checked in a separate pytest process so the plugin can be disabled.
"""

import pytest


def test_importing_package_does_not_register_fixtures(
    pytester: pytest.Pytester,
) -> None:
    # A star import gets exactly __all__: the pool API, no fixtures to register.
    pytester.makeconftest("from pytest_htcondor_mini import *\n")
    pytester.makepyfile(
        """
        def test_pool(htcondor_mini):
            pass
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:htcondor_mini")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*fixture 'htcondor_mini' not found*"])
