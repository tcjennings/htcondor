"""Missing HTCondor bindings error the pool tests, unless skipping is opted into.

Broken bindings always error them. Checked in a separate pytest process so the
import can be blocked or broken.
"""

import pytest
from pytest_htcondor_mini import MiniPool

# Runs before any test; makes `import htcondor2` raise ImportError.
BLOCK_HTCONDOR = "import sys\nsys.modules['htcondor2'] = None\n"

SKIP_ENV = "HTCONDOR_MINI_SKIP_UNAVAILABLE"

POOL_TESTS = """
def test_plain():
    pass

def test_pool(htcondor_mini):
    pass

def test_schedd(schedd):
    pass

def test_collector(collector):
    pass
"""


@pytest.fixture(autouse=True)
def _no_skip_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # each test sets what it means to; don't inherit the developer's setting
    monkeypatch.delenv(SKIP_ENV, raising=False)


def test_pool_tests_error_without_htcondor_by_default(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeconftest(BLOCK_HTCONDOR)
    pytester.makepyfile(POOL_TESTS)
    result = pytester.runpytest_subprocess()
    result.assert_outcomes(passed=1, errors=3)
    # says why, and how to skip or deselect instead
    result.stdout.fnmatch_lines(
        [
            "*HTCondor Python bindings not importable*",
            "*--htcondor-mini-skip-unavailable*HTCONDOR_MINI_SKIP_UNAVAILABLE=1*",
            '*-m "not htcondor_mini"*',
        ]
    )


def _run_without_htcondor(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    env: str | None,
    ini: str | None,
) -> pytest.RunResult:
    if env is not None:
        monkeypatch.setenv(SKIP_ENV, env)
    if ini is not None:
        pytester.makeini(f"[pytest]\nhtcondor_mini_skip_unavailable = {ini}\n")
    pytester.makeconftest(BLOCK_HTCONDOR)
    pytester.makepyfile(POOL_TESTS)
    return pytester.runpytest_subprocess("-rs", *args)


SKIP_OPTION = ["--htcondor-mini-skip-unavailable"]


# Precedence: command-line option, then environment variable, then ini setting.
@pytest.mark.parametrize(
    ("args", "env", "ini"),
    [
        pytest.param(SKIP_OPTION, None, None, id="option"),
        pytest.param([], "1", None, id="env-1"),
        pytest.param([], "true", None, id="env-true"),
        pytest.param([], None, "true", id="ini"),
        pytest.param(SKIP_OPTION, "0", None, id="option-over-env"),
    ],
)
def test_skip_unavailable_opt_in(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    env: str | None,
    ini: str | None,
) -> None:
    result = _run_without_htcondor(pytester, monkeypatch, args, env, ini)
    assert result.ret == pytest.ExitCode.OK
    result.assert_outcomes(passed=1, skipped=3)
    result.stdout.fnmatch_lines(["*SKIPPED*HTCondor Python bindings not importable*"])


@pytest.mark.parametrize(
    ("env", "ini"),
    [
        pytest.param(None, "false", id="ini-false"),
        pytest.param("0", "true", id="env-over-ini"),
    ],
)
def test_skip_unavailable_opted_out(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    env: str | None,
    ini: str | None,
) -> None:
    result = _run_without_htcondor(pytester, monkeypatch, [], env, ini)
    result.assert_outcomes(passed=1, errors=3)


# Found by the plugin's check, but fails to import, as when a native library is
# missing. Shadows the real package: `python -m pytest` puts the cwd first.
BROKEN_HTCONDOR = 'raise ImportError("libcondor_utils.dylib not found")\n'


def test_pool_tests_error_with_broken_htcondor_even_if_skipping(
    htcondor_mini_pool: MiniPool,  # gets past the Docker check, so needs Docker
    pytester: pytest.Pytester,
) -> None:
    pytester.mkpydir("htcondor2").joinpath("__init__.py").write_text(BROKEN_HTCONDOR)
    pytester.makepyfile(
        """
        def test_pool(htcondor_mini):
            pass
        """
    )
    # a broken install isn't "unavailable": opting into skips doesn't hide it
    result = pytester.runpytest_subprocess("--htcondor-mini-skip-unavailable")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*ImportError: libcondor_utils.dylib not found*"])
