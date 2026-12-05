"""pytest fixtures for testing against an ``htcondor/mini`` container.

Installing this package registers it as a pytest plugin (``pytest11`` entry
point named ``htcondor_mini``); no ``conftest.py`` line is needed. Disable it
for a run with ``-p no:htcondor_mini``.

Fixtures
--------
htcondor_mini_pool  (session)  The running :class:`MiniPool`, started once per
                               session. Doesn't touch this process's environment
                               or HTCondor config; use ``pool.env`` yourself.
htcondor_mini       (module)   The same pool, with the process configured for it
                               in each test module that uses it: the environment
                               is set to ``pool.env`` (``CONDOR_CONFIG=ONLY_ENV``
                               plus ``_CONDOR_*``; no config file) and htcondor2's
                               config reloaded, then both are restored at the end
                               of the module. Tests that request it can
                               ``import htcondor2``.
collector           (function) ``htcondor2.Collector`` for the pool.
schedd              (function) ``htcondor2.Schedd`` for the pool; any jobs left in
                               the queue when the test ends are removed.

HTCondor config is global to the process, so it is applied per module: test
modules that don't use these fixtures keep their own environment and config,
whatever order modules run in. Within a module that does, the pool's config is
in place from the first test that uses it to the end of the module, so keep
tests that need other HTCondor config in other modules. Applying and restoring
both reload the config from the environment, which discards settings made with
``htcondor2.param[...] = ...`` rather than in the environment.

Options: ``--htcondor-mini-image`` (default ``htcondor/mini:lts``), or the
``HTCONDOR_MINI_IMAGE`` environment variable.

How it works: the container's shared port listens on a free host port P,
published as 127.0.0.1:P -> P, and daemons advertise 127.0.0.1
(TCP_FORWARDING_HOST). So every address the collector hands out is reachable
from the host. The container's default FS auth can't work across the container
boundary, so the client authenticates with an IDTOKEN minted inside the container.
"""

from __future__ import annotations

import contextlib
import importlib
import os
import socket
import tempfile
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    # For type checking only: importing htcondor2 reads its config, which must
    # wait until the fixture has set the environment (see import_htcondor).
    import htcondor2
    from classad2 import ClassAd
    from htcondor2 import Collector, Schedd, Submit

DEFAULT_IMAGE = "htcondor/mini:lts"
HOSTNAME = "htc-mini"  # fixed so UID_DOMAIN (and thus token identities) are stable
DEFAULT_USER = "submituser"  # unprivileged user pre-created in the image

# HoldReasonCode 16: job is held while its input is being spooled; not a failure.
_HOLD_SPOOLING_INPUT = 16


class MiniPoolError(RuntimeError):
    pass


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@dataclass
class MiniPool:
    container: Any  # testcontainers DockerContainer
    port: int
    workdir: Path
    uid_domain: str
    token_dir: Path  # client's SEC_TOKEN_DIRECTORY; every token in it is offered
    _platform: tuple[str, str] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        # The htcondor2 module, for the methods below. import_module() is typed
        # as returning a plain ModuleType, whose attributes are all Any; mypy
        # sees the real module instead (the else branch is the one that runs).
        if TYPE_CHECKING:
            self.htcondor = htcondor2
        else:
            self.htcondor = importlib.import_module("htcondor2")

    @property
    def env(self) -> dict[str, str]:
        """Client configuration as environment variables.

        ``CONDOR_CONFIG=ONLY_ENV`` means no config file is read at all, so the
        pool is configured only by these ``_CONDOR_*`` settings. Apply them to
        ``os.environ`` (then ``htcondor2.reload_config()``) or pass them to a
        subprocess, e.g. ``subprocess.run(["condor_q"], env={**os.environ, **pool.env})``.
        """
        return {
            "CONDOR_CONFIG": "ONLY_ENV",
            "_CONDOR_COLLECTOR_HOST": f"127.0.0.1:{self.port}",
            "_CONDOR_SEC_TOKEN_DIRECTORY": str(self.token_dir),
            "_CONDOR_SEC_CLIENT_AUTHENTICATION_METHODS": "IDTOKENS",
            "_CONDOR_LOG": str(self.workdir / "log"),
        }

    # -- container helpers ------------------------------------------------
    def exec(self, *cmd: str, check: bool = True) -> str:
        """Run a command in the container; return its combined output."""
        code, out = self.container.exec(list(cmd))
        text = out.decode(errors="replace") if isinstance(out, bytes) else str(out)
        if check and code != 0:
            raise MiniPoolError(f"{' '.join(cmd)!r} exited {code}:\n{text}")
        return text

    def create_token(
        self,
        user: str = DEFAULT_USER,
        *,
        authz: list[str] | None = None,
        lifetime: int | None = None,
    ) -> str:
        """Mint an IDTOKEN for ``user@UID_DOMAIN`` inside the container and return it.

        ``authz`` limits the token to the given authorization levels, e.g. ["READ"].
        Pass the result to ``htcondor2.SecurityContext(token=...)`` (accepted by
        ``Collector`` and ``htcondor2.ping``) to act as another identity.
        """
        cmd = ["condor_token_create", "-identity", f"{user}@{self.uid_domain}"]
        for level in authz or []:
            cmd += ["-authz", level]
        if lifetime is not None:
            cmd += ["-lifetime", str(lifetime)]
        return self.exec(*cmd).strip()

    def mint_token(
        self,
        user: str = DEFAULT_USER,
        *,
        authz: list[str] | None = None,
        lifetime: int | None = None,
        name: str | None = None,
    ) -> Path:
        """Mint a token (see create_token) and add it to the client's token dir.

        Every token in that directory is offered to the pool, and HTCondor caches
        security sessions per process, so this is for setup (e.g. extra users),
        not for switching identity mid-session.
        """
        token = self.create_token(user, authz=authz, lifetime=lifetime)
        path = self.token_dir / (name or user)
        path.write_text(token + "\n")
        path.chmod(0o600)
        return path

    # -- binding helpers --------------------------------------------------
    def collector(self) -> Collector:
        return self.htcondor.Collector(f"127.0.0.1:{self.port}")

    def schedd(self) -> Schedd:
        coll = self.collector()
        ads = coll.query(self.htcondor.AdTypes.Schedd, projection=["Name"])
        if not ads:
            raise MiniPoolError("no schedd ad in collector")
        return self.htcondor.Schedd(
            coll.locate(self.htcondor.DaemonTypes.Schedd, ads[0]["Name"])
        )

    @property
    def platform(self) -> tuple[str, str]:
        """(OpSys, Arch) of the container's execution slot, e.g. ("LINUX", "aarch64")."""
        if self._platform is None:
            ad = self.collector().query(
                self.htcondor.AdTypes.Startd, projection=["OpSys", "Arch"]
            )[0]
            self._platform = (ad["OpSys"], ad["Arch"])
        return self._platform

    @property
    def requirements(self) -> str:
        """Requirements that match the container's slot.

        condor_submit fills in the *submit host's* OpSys/Arch (macOS/arm64) unless
        both are mentioned, so jobs submitted from the host would never match.
        """
        opsys, arch = self.platform
        return f'(OpSys == "{opsys}") && (Arch == "{arch}")'

    def submit_and_wait(
        self,
        description: Mapping[str, str] | Submit,
        *,
        workdir: os.PathLike[str] | str,
        schedd: Schedd | None = None,
        timeout: float = 120,
        count: int = 1,
    ) -> list[ClassAd]:
        """Submit with input spooling, wait for all procs to finish, retrieve output.

        ``workdir`` is the job's initialdir on the host: relative input files are
        read from it and output files are written back into it. Returns the final
        job ads, one per proc. Raises MiniPoolError on hold or timeout.
        """
        schedd = schedd or self.schedd()
        desc = (
            dict(description)
            if isinstance(description, Mapping)
            else dict(description.items())
        )
        desc.setdefault("requirements", self.requirements)
        desc.setdefault("should_transfer_files", "YES")
        desc.setdefault("when_to_transfer_output", "ON_EXIT")
        desc["initialdir"] = str(Path(workdir).resolve())

        result = schedd.submit(self.htcondor.Submit(desc), count=count, spool=True)
        constraint = f"ClusterId == {result.cluster()}"
        projection = ["ProcId", "JobStatus", "HoldReason", "HoldReasonCode", "ExitCode"]
        try:
            # spooling fails client-side (e.g. missing input file) -> HTCondorException
            schedd.spool(result)
            deadline = time.monotonic() + timeout
            while True:
                ads = schedd.query(constraint, projection=projection)
                held = [
                    a
                    for a in ads
                    if a["JobStatus"] == 5
                    and a.get("HoldReasonCode") != _HOLD_SPOOLING_INPUT
                ]
                if held:
                    raise MiniPoolError(
                        f"job {result.cluster()}.{held[0]['ProcId']} held: "
                        f"{held[0].get('HoldReason')}"
                    )
                if ads and all(a["JobStatus"] == 4 for a in ads):
                    break
                if time.monotonic() > deadline:
                    raise MiniPoolError(
                        f"cluster {result.cluster()} not done after {timeout}s: "
                        f"{[(a['ProcId'], a['JobStatus']) for a in ads]}"
                    )
                time.sleep(0.5)
            schedd.retrieve(constraint)
            return sorted(schedd.query(constraint), key=lambda a: a["ProcId"])
        finally:
            schedd.act(self.htcondor.JobAction.Remove, constraint)

    # -- lifecycle --------------------------------------------------------
    def wait_ready(self, timeout: float = 120) -> None:
        """Block until a schedd and a slot are in the collector and tokens can be signed."""
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            code, out = self.container.exec(
                ["sh", "-c", "condor_status -schedd -af Name && condor_status -af Name"]
            )
            last = out.decode(errors="replace") if isinstance(out, bytes) else str(out)
            if code == 0 and len(last.split()) >= 2:
                code, _ = self.container.exec(
                    ["condor_token_create", "-identity", f"probe@{self.uid_domain}"]
                )
                if code == 0:
                    return
            time.sleep(1)
        logs = b"".join(self.container.get_logs()).decode(errors="replace")[-4000:]
        raise MiniPoolError(f"pool not ready after {timeout}s (last: {last!r})\n{logs}")

    def prepare_client_dirs(self) -> None:
        """Create the token and log directories that :attr:`env` points at."""
        self.token_dir.mkdir(parents=True, exist_ok=True)
        self.token_dir.chmod(0o700)
        (self.workdir / "log").mkdir(exist_ok=True)


def start_mini_pool(
    image: str = DEFAULT_IMAGE,
    workdir: Path | None = None,
    token_dir: Path | None = None,
    attempts: int = 3,
) -> MiniPool:
    """Start a container and return a ready MiniPool (caller must stop ``.container``).

    ``token_dir`` defaults to ``workdir/tokens.d``. The client config lives in
    :attr:`MiniPool.env`; nothing is applied to this process's environment.
    (The pool imports ``htcondor2``, though, and htcondor2 sets
    ``CONDOR_CONFIG=/dev/null`` itself if it's first imported with no config.)
    """
    from testcontainers.core.container import DockerContainer

    workdir = Path(workdir or tempfile.mkdtemp(prefix="htcondor-mini-"))
    token_dir = Path(token_dir or workdir / "tokens.d")
    last_exc: Exception | None = None
    for _ in range(attempts):  # retry if another process grabs the free port first
        port = _free_port()
        container = (
            DockerContainer(image)
            .with_kwargs(hostname=HOSTNAME)
            .with_env("_CONDOR_COLLECTOR_PORT", str(port))  # shared port follows it
            .with_env("_CONDOR_TCP_FORWARDING_HOST", "127.0.0.1")
        )
        # with_bind_ports() can't bind a host IP; docker-py's ports mapping
        # (passed through by start()) can. Keep the pool off external interfaces.
        # (testcontainers types the value as a bare host port, hence the ignore.)
        container.ports[f"{port}/tcp"] = ("127.0.0.1", port)  # type: ignore[assignment]
        try:
            container.start()
        except Exception as exc:  # noqa: BLE001 - docker raises APIError on port clash
            last_exc = exc
            # best effort: the container may never have started
            with contextlib.suppress(Exception):
                container.stop()
            continue
        try:
            uid_domain = container.exec(["condor_config_val", "UID_DOMAIN"])[1]
            pool = MiniPool(
                container,
                port,
                workdir,
                uid_domain.decode().strip()
                if isinstance(uid_domain, bytes)
                else str(uid_domain).strip(),
                token_dir,
            )
            pool.wait_ready()
            pool.prepare_client_dirs()
            pool.mint_token(DEFAULT_USER)
            return pool
        except Exception:
            container.stop()
            raise
    raise MiniPoolError(f"could not start {image}: {last_exc}")


# ---------------------------------------------------------------- pytest glue
def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--htcondor-mini-image",
        default=os.environ.get("HTCONDOR_MINI_IMAGE", DEFAULT_IMAGE),
        help=f"htcondor/mini image to test against (default {DEFAULT_IMAGE})",
    )


def _htcondor_unavailable() -> str | None:
    """Return why the HTCondor Python bindings can't be imported, or None."""
    try:
        # Importing reads the config; ONLY_ENV avoids the "CONDOR_CONFIG is
        # unset" warning. The fixture reloads the real config afterwards.
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("CONDOR_CONFIG", "ONLY_ENV")
            import htcondor2  # noqa: F401
        return None
    except ImportError as exc:
        return f"HTCondor Python bindings not importable: {exc}"


def _docker_available() -> str | None:
    try:
        import docker

        docker.from_env().ping()
        return None
    except Exception as exc:  # noqa: BLE001
        return f"Docker is not available: {exc}"


def import_htcondor() -> ModuleType:
    """Import ``htcondor2`` and re-read its config from the current environment.

    htcondor2 reads its config when first imported (warning if none is found)
    and never again on its own. Call this after changing ``CONDOR_CONFIG`` or
    ``_CONDOR_*`` variables, instead of importing htcondor2 before they're set.
    """
    htcondor2 = importlib.import_module("htcondor2")  # typed as a module, not Any
    htcondor2.reload_config()
    return htcondor2


@pytest.fixture(scope="session")
def htcondor_mini_pool(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[MiniPool]:
    """The pool's container, started once per session (see :func:`htcondor_mini`)."""
    # Skip (not fail) every test that needs the pool if either is missing.
    # A session fixture's skip is cached, so this check runs once per session.
    reason = _htcondor_unavailable() or _docker_available()
    if reason:
        pytest.skip(reason)

    # start_mini_pool only talks to the container: it doesn't change this
    # process's environment or HTCondor config. (_htcondor_unavailable has
    # already imported htcondor2, so MiniPool's import doesn't read config.)
    pool = start_mini_pool(
        request.config.getoption("--htcondor-mini-image"),
        workdir=tmp_path_factory.mktemp("htcondor-mini"),
        token_dir=tmp_path_factory.mktemp("htcondor-tokens"),
    )
    try:
        yield pool
    finally:
        pool.container.stop()


@pytest.fixture(scope="module")
def htcondor_mini(htcondor_mini_pool: MiniPool) -> Iterator[MiniPool]:
    """The pool, with this process's HTCondor config pointed at it for the module."""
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
        import_htcondor()
        try:
            yield pool
        finally:
            mp.undo()
            import_htcondor()  # back to the config the environment describes


@pytest.fixture
def collector(htcondor_mini: MiniPool) -> Collector:
    return htcondor_mini.collector()


@pytest.fixture
def schedd(htcondor_mini: MiniPool) -> Iterator[Schedd]:
    s = htcondor_mini.schedd()
    yield s
    # don't let one test's leftover jobs affect the next (raises if there are none)
    with contextlib.suppress(Exception):
        s.act(htcondor_mini.htcondor.JobAction.Remove, "true")
