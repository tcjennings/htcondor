"""The pytest plugin: an ``htcondor/mini`` pool for tests, and fixtures to use it.

Registered through the ``pytest11`` entry point named ``htcondor_mini``; disable
it for a run with ``-p no:htcondor_mini``. Choose the image with
``--htcondor-mini-image`` or the ``HTCONDOR_MINI_IMAGE`` environment variable
(default ``htcondor/mini:lts``).

See Also
--------
htcondor_mini_pool : The pool, started once per session.
htcondor_mini : The pool, with this process configured for it per test module.
collector : An ``htcondor2.Collector`` for the pool.
schedd : An ``htcondor2.Schedd`` for the pool.
htcondor_mini_mounts : Host paths to bind-mount into the pool's container.
htcondor_mini_env : Environment variables for the pool's container.

Notes
-----
HTCondor's config is global to the process, so it is applied per test module:
modules that don't use these fixtures keep their own environment and config,
whatever order modules run in. Within a module that does, the pool's config is
in place from the first test that uses it until the module ends, so put tests
that need other HTCondor config in other modules.

Every test that uses these fixtures, directly or through other fixtures, gets
the ``htcondor_mini`` marker, so ``-m "not htcondor_mini"`` deselects them.

If ``htcondor2`` isn't installed or Docker isn't reachable, tests that use the
fixtures error. To skip them instead, as where they can't run (no Docker,
Windows, a platform without HTCondor wheels), opt in with
``--htcondor-mini-skip-unavailable``, ``HTCONDOR_MINI_SKIP_UNAVAILABLE=1``, or
``htcondor_mini_skip_unavailable = true`` in the pytest config, in that order of
precedence. If ``htcondor2`` is installed but fails to import, they error
regardless.
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
from typing import TYPE_CHECKING

import pytest

from ._pool import DEFAULT_IMAGE, MiniPool, mini_pool, reload_htcondor_config

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from htcondor2 import Collector, Schedd


MARKER = "htcondor_mini"
_POOL_FIXTURES = frozenset(
    {"htcondor_mini_pool", "htcondor_mini", "collector", "schedd"}
)
_SKIP_OPTION = "--htcondor-mini-skip-unavailable"
_SKIP_ENV = "HTCONDOR_MINI_SKIP_UNAVAILABLE"
_SKIP_INI = "htcondor_mini_skip_unavailable"


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add the plugin's command-line and config options.

    Parameters
    ----------
    parser : pytest.Parser
        The parser for pytest's command line and config.
    """
    group = parser.getgroup("htcondor-mini", "HTCondor mini pool")
    group.addoption(
        "--htcondor-mini-image",
        default=os.environ.get("HTCONDOR_MINI_IMAGE", DEFAULT_IMAGE),
        help=f"htcondor/mini image to test against (default {DEFAULT_IMAGE})",
    )
    group.addoption(
        _SKIP_OPTION,
        action="store_true",
        default=None,  # not given: fall back to the environment, then the config
        help=(
            "skip, instead of erroring, tests that need the pool when Docker or "
            f"the HTCondor bindings are unavailable (also {_SKIP_ENV}=1, or "
            f"{_SKIP_INI} in the config)"
        ),
    )
    parser.addini(
        _SKIP_INI,
        type="bool",
        default=False,
        help=(
            "skip, instead of erroring, tests that need the pool when Docker or "
            "the HTCondor bindings are unavailable"
        ),
    )


def pytest_configure(config: pytest.Config) -> None:
    """Register the ``htcondor_mini`` marker.

    Parameters
    ----------
    config : pytest.Config
        The pytest config.
    """
    config.addinivalue_line(
        "markers",
        f"{MARKER}: uses the htcondor/mini pool; added automatically to every "
        "test that uses the plugin's fixtures",
    )


# Before pytest's own -m/-k deselection, which is also in this hook.
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every test that uses the pool's fixtures with ``htcondor_mini``.

    Parameters
    ----------
    items : list of pytest.Item
        The collected tests.

    Notes
    -----
    A test's ``fixturenames`` includes fixtures it gets through other fixtures,
    so those are marked too. One that only asks for the pool at run time, with
    ``request.getfixturevalue``, can't be seen here; mark it yourself.
    """
    for item in items:
        if _POOL_FIXTURES.intersection(getattr(item, "fixturenames", ())):
            item.add_marker(MARKER)


def _skip_unavailable(config: pytest.Config) -> bool:
    """Whether to skip, rather than error, tests that can't get the pool.

    Parameters
    ----------
    config : pytest.Config
        The pytest config.

    Returns
    -------
    bool
        The command-line option if given, else the environment variable if
        set, else the config setting.
    """
    if (option := config.getoption(_SKIP_OPTION)) is not None:
        return bool(option)
    if (env := os.environ.get(_SKIP_ENV)) is not None:
        return env.strip().lower() in {"1", "true", "yes", "on"}
    return bool(config.getini(_SKIP_INI))


def _htcondor_unavailable() -> str | None:
    """Check whether the HTCondor Python bindings are installed.

    Returns
    -------
    str or None
        Why they aren't, or None if they are.

    Notes
    -----
    This only finds the package; it doesn't import it. ``htcondor2`` reads its
    config when first imported, so importing it here would fix the config for
    the rest of the process, whatever ``CONDOR_CONFIG`` the user's own tests
    rely on. As a result, an installed package that fails to import (a broken
    install) passes this check, then raises when a fixture first imports it,
    so those tests error instead of being skipped.
    """
    try:
        spec = importlib.util.find_spec("htcondor2")
    except (ImportError, ValueError) as exc:
        return f"HTCondor Python bindings not importable: {exc}"
    if spec is None:
        return "HTCondor Python bindings not importable: no module named 'htcondor2'"
    return None


def _docker_available() -> str | None:
    """Check whether the Docker daemon is reachable.

    Returns
    -------
    str or None
        Why it isn't, or None if it is.
    """
    import docker.errors

    # Every way of not reaching the daemon (no socket, refused connection,
    # malformed DOCKER_HOST) raises DockerException; APIError subclasses it.
    try:
        with contextlib.closing(docker.from_env()) as client:
            client.ping()
    except docker.errors.DockerException as exc:
        return f"Docker is not available: {exc}"
    return None


# A fixture's arguments are other fixtures that pytest injects, not parameters
# a caller passes, so they aren't listed under Parameters (PR01).
@pytest.fixture(scope="session")
def htcondor_mini_pool(  # numpydoc ignore=PR01
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    htcondor_mini_mounts: Mapping[os.PathLike[str] | str, str],
    htcondor_mini_env: Mapping[str, str],
) -> Iterator[MiniPool]:
    """Yield the pool, started once per session.

    This process's environment and HTCondor config are left untouched. Use
    ``htcondor_mini`` to have them pointed at the pool, or apply ``pool.env``
    yourself, for example to a subprocess.

    The container gets the mounts and environment from the
    ``htcondor_mini_mounts`` and ``htcondor_mini_env`` fixtures; override them
    to customise it.

    Yields
    ------
    MiniPool
        The running pool, stopped when the session ends.
    """
    # Error every test that needs the pool if either is missing, so a broken
    # setup can't pass as skipped tests, unless skipping was opted into; a
    # broken htcondor2 install always fails (see _htcondor_unavailable).
    # A session fixture's outcome is cached, so this check runs once per session.
    reason = _htcondor_unavailable() or _docker_available()
    if reason:
        if _skip_unavailable(request.config):
            pytest.skip(reason)
        pytest.fail(
            f"{reason}\nTo skip tests that need the pool when it's unavailable, "
            f"pass {_SKIP_OPTION} or set {_SKIP_ENV}=1; to leave them out, "
            f'pass -m "not {MARKER}".',
            pytrace=False,
        )

    # Neither the check above nor mini_pool imports htcondor2 or changes this
    # process's environment, so the HTCondor config is left untouched.
    with mini_pool(
        request.config.getoption("--htcondor-mini-image"),
        workdir=tmp_path_factory.mktemp("htcondor-mini"),
        token_dir=tmp_path_factory.mktemp("htcondor-tokens"),
        mounts=htcondor_mini_mounts,
        env=htcondor_mini_env,
    ) as pool:
        yield pool


# A fixture's arguments are other fixtures that pytest injects, not parameters
# a caller passes, so they aren't listed under Parameters (PR01).
@pytest.fixture(scope="module")
def htcondor_mini(
    htcondor_mini_pool: MiniPool,
) -> Iterator[MiniPool]:  # numpydoc ignore=PR01
    """Yield the pool, with this process's HTCondor config pointed at it.

    For the rest of the test module, the environment is set to ``pool.env``
    (``CONDOR_CONFIG=ONLY_ENV`` plus ``_CONDOR_*`` settings, so no config file
    is read), with any inherited ``_CONDOR_*`` variables removed, and
    ``htcondor2``'s config is reloaded. Tests that use it can ``import
    htcondor2`` and get a client configured for the pool.

    Yields
    ------
    MiniPool
        The same pool as ``htcondor_mini_pool``.

    Notes
    -----
    At the end of the module, the environment is restored and the config
    reloaded again, which discards settings made with
    ``htcondor2.param[...] = ...``.
    """
    # HTCondor config is process-global, so apply it only for this module and
    # restore it afterwards. With ONLY_ENV no config file is read, so drop any
    # inherited _CONDOR_* settings too; the pool is then configured by pool.env
    # alone, whatever earlier tests did to the environment or config.
    pool = htcondor_mini_pool
    with pytest.MonkeyPatch.context() as mp:
        for name in [n for n in os.environ if n.startswith("_CONDOR_")]:
            mp.delenv(name)
        for name, value in pool.env.items():
            mp.setenv(name, value)
        reload_htcondor_config()
        try:
            yield pool
        finally:
            mp.undo()
            reload_htcondor_config()  # back to the config the environment describes


# A fixture's arguments are other fixtures that pytest injects, not parameters
# a caller passes, so they aren't listed under Parameters (PR01).
@pytest.fixture
def collector(htcondor_mini: MiniPool) -> Collector:  # numpydoc ignore=PR01
    """Return a collector client for the pool.

    Returns
    -------
    htcondor2.Collector
        The pool's collector, with this process configured as in
        ``htcondor_mini``.
    """
    return htcondor_mini.collector()


# A fixture's arguments are other fixtures that pytest injects, not parameters
# a caller passes, so they aren't listed under Parameters (PR01).
@pytest.fixture
def schedd(htcondor_mini: MiniPool) -> Iterator[Schedd]:  # numpydoc ignore=PR01
    """Yield a schedd client for the pool, and clear the queue afterwards.

    Yields
    ------
    htcondor2.Schedd
        The pool's schedd, with this process configured as in
        ``htcondor_mini``.

    Notes
    -----
    When the test ends, any jobs left in the queue are removed, so one test's
    jobs can't affect the next.
    """
    import htcondor2

    s = htcondor_mini.schedd()
    yield s
    # don't let one test's leftover jobs affect the next (raises if there are none)
    with contextlib.suppress(htcondor2.HTCondorException):
        s.act(htcondor2.JobAction.Remove, "true")


@pytest.fixture(scope="session")
def htcondor_mini_mounts() -> Mapping[os.PathLike[str] | str, str]:
    """Return a mapping of host paths to mount into the pool's container.

    Returns
    -------
    Mapping[os.PathLike or str, str]
        Host paths, which must exist, mapped to the absolute container path
        to bind-mount each at, read-write. Empty by default. For
        ``submituser`` to write to a mount, it must be writable by
        everyone, such as a directory with mode ``0o777``: its uid
        generally doesn't match yours on a Linux host.

    Notes
    -----
    Override this in the root ``conftest.py``, as a session-scoped fixture.
    A narrower scope fails with ``ScopeMismatch``. The pool is started once
    per session, with the overrides visible to the first test that needs it,
    so an override in a subdirectory's ``conftest.py`` applies or is silently
    ignored depending on which test runs first.
    """
    return {}


@pytest.fixture(scope="session")
def htcondor_mini_env() -> Mapping[str, str]:
    """Return a mapping of environment variables for the pool's container.

    Returns
    -------
    Mapping[str, str]
        Environment variables to set in the pool's container, such as
        ``_CONDOR_*`` settings for its daemons. ``_CONDOR_COLLECTOR_PORT`` and
        ``_CONDOR_TCP_FORWARDING_HOST`` are set by the pool and can't be given.
        Empty by default.

    Notes
    -----
    Override this in the root ``conftest.py``, as a session-scoped fixture.
    A narrower scope fails with ``ScopeMismatch``. The pool is started once
    per session, with the overrides visible to the first test that needs it,
    so an override in a subdirectory's ``conftest.py`` applies or is silently
    ignored depending on which test runs first.
    """
    return {}
