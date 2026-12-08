"""A throwaway HTCondor pool in an ``htcondor/mini`` container.

The container's shared port listens on a free host port P, published as
127.0.0.1:P -> P, and daemons advertise 127.0.0.1 (TCP_FORWARDING_HOST). So every
address the collector hands out is reachable from the host. The container's
default FS auth can't work across the container boundary, so the client
authenticates with an IDTOKEN minted inside the container.

Nothing here depends on pytest; the fixtures live in :mod:`.plugin`.
"""

from __future__ import annotations

import contextlib
import socket
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias

if TYPE_CHECKING:
    # At runtime htcondor2 is imported only inside the functions that use it:
    # importing it reads its config, which must wait until the fixture has set
    # the environment (see reload_htcondor_config).
    import os
    from collections.abc import Generator, Sequence

    from classad2 import ClassAd
    from htcondor2 import Collector, Schedd, Submit
    from testcontainers.core.container import DockerContainer

DEFAULT_IMAGE = "htcondor/mini:lts"
HOSTNAME = "htc-mini"  # fixed so UID_DOMAIN (and thus token identities) are stable
DEFAULT_USER = "submituser"  # unprivileged user pre-created in the image

# Container environment that _start_container sets; the pool depends on it.
_RESERVED_ENV = frozenset({"_CONDOR_COLLECTOR_PORT", "_CONDOR_TCP_FORWARDING_HOST"})

# HoldReasonCode 16: job is held while its input is being spooled; not a failure.
_HOLD_SPOOLING_INPUT = 16

# Authorization levels a token can be limited to. condor_token_create accepts any
# string, and a token limited to a misspelt level is silently useless, so the
# type is the only check.
AuthzLevel: TypeAlias = Literal[
    "READ",
    "WRITE",
    "ADMINISTRATOR",
    "CONFIG",
    "DAEMON",
    "NEGOTIATOR",
    "ADVERTISE_MASTER",
    "ADVERTISE_STARTD",
    "ADVERTISE_SCHEDD",
]


class MiniPoolError(RuntimeError):
    """The pool couldn't be started, or a command or job in it failed.

    The message carries the details: the failing command and its output, the
    job's hold reason, or the tail of the container's log.
    """


def _free_port() -> int:
    """Pick a TCP port on 127.0.0.1 that is free right now.

    Returns
    -------
    int
        The port number.

    Notes
    -----
    The port is released before it's used, so another process can take it
    first; :func:`_start_container` retries on a new port when that happens.
    """
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@dataclass
class MiniPool:
    """A running HTCondor pool in a container, and the client config to reach it.

    Get one from :func:`mini_pool` or the ``htcondor_mini`` fixtures rather than
    constructing it: they start the container and wait until it's ready.

    Attributes
    ----------
    container : DockerContainer
        The running ``htcondor/mini`` container.
    port : int
        Host port of the pool's shared port, on 127.0.0.1. The collector and
        every daemon are reached through it.
    workdir : Path
        Host directory for client-side files, such as the client's log
        directory.
    uid_domain : str
        The pool's ``UID_DOMAIN``. Token identities are ``user@uid_domain``.
    token_dir : Path
        The client's ``SEC_TOKEN_DIRECTORY``. Every token in it is offered when
        connecting to the pool.

    Notes
    -----
    The methods that talk to the pool through the bindings (:meth:`collector`,
    :meth:`schedd`, :meth:`submit_and_wait`) authenticate with this process's
    HTCondor config, so :attr:`env` must be applied first. The ``htcondor_mini``
    fixture does this for each test module that uses it.
    """

    container: DockerContainer
    port: int
    workdir: Path
    uid_domain: str
    token_dir: Path

    # numpydoc's linter reads source and treats properties as methods (RT01);
    # numpydoc documents properties like attributes, with no Returns section.
    @property
    def env(self) -> dict[str, str]:  # numpydoc ignore=RT01
        """Client configuration for this pool, as environment variables.

        ``CONDOR_CONFIG=ONLY_ENV`` means no config file is read at all, so the
        client is configured only by these ``_CONDOR_*`` settings. Apply them to
        ``os.environ`` and then call :func:`reload_htcondor_config`, or pass
        them to a subprocess::

            subprocess.run(["condor_q"], env={**os.environ, **pool.env})
        """
        return {
            "CONDOR_CONFIG": "ONLY_ENV",
            "_CONDOR_COLLECTOR_HOST": f"127.0.0.1:{self.port}",
            "_CONDOR_SEC_TOKEN_DIRECTORY": str(self.token_dir),
            "_CONDOR_SEC_CLIENT_AUTHENTICATION_METHODS": "IDTOKENS",
            "_CONDOR_LOG": str(self.workdir / "log"),
        }

    # -- container helpers ------------------------------------------------
    def mint_token(
        self,
        user: str = DEFAULT_USER,
        *,
        authz: Sequence[AuthzLevel] = (),
        lifetime: int | None = None,
    ) -> str:
        """Mint an IDTOKEN for ``user@UID_DOMAIN`` inside the container.

        The token isn't installed anywhere. To act as its identity, pass it as
        ``htcondor2.SecurityContext(token=...)`` to the calls that accept one,
        such as ``htcondor2.Collector`` and ``htcondor2.ping``.

        Parameters
        ----------
        user : str, default DEFAULT_USER
            User name for the token's identity.
        authz : sequence of AuthzLevel, default ()
            Authorization levels to limit the token to, such as ``["READ"]``.
            Empty means no limit beyond what the identity is allowed.
        lifetime : int, optional
            Lifetime in seconds. If not given, ``condor_token_create``'s
            default applies.

        Returns
        -------
        str
            The signed token.

        Raises
        ------
        MiniPoolError
            If ``condor_token_create`` fails.

        See Also
        --------
        install_token : Mint a token and install it for every client to use.
        """
        cmd = ["condor_token_create", "-identity", f"{user}@{self.uid_domain}"]
        for level in authz:
            cmd += ["-authz", level]
        if lifetime is not None:
            cmd += ["-lifetime", str(lifetime)]
        result = self.container.exec(cmd)
        output = result.output.decode(errors="replace")
        if result.exit_code != 0:
            raise MiniPoolError(
                f"{' '.join(cmd)!r} exited {result.exit_code}:\n{output}"
            )
        return output.strip()

    def install_token(
        self,
        user: str = DEFAULT_USER,
        *,
        authz: Sequence[AuthzLevel] = (),
        lifetime: int | None = None,
    ) -> Path:
        """Mint a token and write it into the client's token directory.

        Every client using this pool's config, in this process or a subprocess,
        then offers the token when connecting.

        Parameters
        ----------
        user : str, default DEFAULT_USER
            User name for the token's identity.
        authz : sequence of AuthzLevel, default ()
            Authorization levels to limit the token to. Empty means no limit
            beyond what the identity is allowed.
        lifetime : int, optional
            Lifetime in seconds. If not given, ``condor_token_create``'s
            default applies.

        Returns
        -------
        Path
            The token file: a new file in :attr:`token_dir`, named after
            `user` and readable only by its owner.

        Raises
        ------
        MiniPoolError
            If ``condor_token_create`` fails.

        See Also
        --------
        mint_token : Mint a token without installing it.

        Notes
        -----
        Every token in the directory is offered, and HTCondor caches security
        sessions per process. Use this for setup, such as adding users, not
        for switching identity partway through a session; use
        :meth:`mint_token` with a ``SecurityContext`` for that.
        """
        token = self.mint_token(user, authz=authz, lifetime=lifetime)
        # HTCondor reads every file in the directory, whatever its name; a unique
        # one means installing another token never replaces an earlier one.
        fd, name = tempfile.mkstemp(dir=self.token_dir, prefix=f"{user}-")
        with open(fd, "w") as f:  # mkstemp creates it readable only by its owner
            f.write(token + "\n")
        return Path(name)

    # -- binding helpers --------------------------------------------------
    def collector(self) -> Collector:
        """Connect to the pool's collector.

        Returns
        -------
        htcondor2.Collector
            A collector client for the pool.
        """
        import htcondor2

        return htcondor2.Collector(f"127.0.0.1:{self.port}")

    def schedd(self) -> Schedd:
        """Locate the pool's schedd through its collector.

        Returns
        -------
        htcondor2.Schedd
            A schedd client for the pool.

        Raises
        ------
        MiniPoolError
            If the collector has no schedd ad.
        """
        import htcondor2

        coll = self.collector()
        ads = coll.query(htcondor2.AdTypes.Schedd, projection=["Name"])
        if not ads:
            raise MiniPoolError("no schedd ad in collector")
        return htcondor2.Schedd(
            coll.locate(htcondor2.DaemonTypes.Schedd, ads[0]["Name"])
        )

    # numpydoc's linter reads source and treats properties as methods (RT01);
    # numpydoc documents properties like attributes, with no Returns section.
    @cached_property
    def platform(self) -> tuple[str, str]:  # numpydoc ignore=RT01
        """``(OpSys, Arch)`` of the container's slot, such as ``("LINUX", "aarch64")``.

        Queried from the collector on first access, then cached.
        """
        import htcondor2

        ad = self.collector().query(
            htcondor2.AdTypes.Startd, projection=["OpSys", "Arch"]
        )[0]
        return (ad["OpSys"], ad["Arch"])

    # numpydoc's linter reads source and treats properties as methods (RT01);
    # numpydoc documents properties like attributes, with no Returns section.
    @property
    def requirements(self) -> str:  # numpydoc ignore=RT01
        """A job ``requirements`` expression that matches the container's slot.

        Unless a job's requirements mention both ``OpSys`` and ``Arch``,
        HTCondor fills in the *submit host's* values (macOS on arm64, say), and
        a job submitted from the host would never match the Linux slot.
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
        """Submit a job, wait for every proc to complete, and retrieve its output.

        Input files are spooled from the host to the pool, and output files are
        transferred back when the job completes.

        Parameters
        ----------
        description : mapping of str to str, or htcondor2.Submit
            The submit description. ``requirements`` defaults to
            :attr:`requirements`, ``should_transfer_files`` to ``YES`` and
            ``when_to_transfer_output`` to ``ON_EXIT``; ``initialdir`` is always
            replaced by `workdir`.
        workdir : path-like
            The job's initial directory on the host. Relative input files are
            read from it, and output files are written back to it.
        schedd : htcondor2.Schedd, optional
            The schedd to submit to. Defaults to :meth:`schedd`.
        timeout : float, default 120
            Seconds to wait for the procs to complete, counted from when the
            input has been spooled.
        count : int, default 1
            Number of procs to submit.

        Returns
        -------
        list of classad2.ClassAd
            The final job ad of each proc, in ``ProcId`` order.

        Raises
        ------
        MiniPoolError
            If a proc is held, or the procs don't complete within `timeout`.
        htcondor2.HTCondorException
            If spooling fails, for example because an input file is missing, or
            if removing the completed job from the queue fails.

        Notes
        -----
        The job is removed from the queue afterwards, whatever the outcome. If
        the job fails, that error is the one raised, even if removing the job
        fails too.
        """
        import htcondor2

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

        result = schedd.submit(htcondor2.Submit(desc), count=count, spool=True)
        constraint = f"ClusterId == {result.cluster()}"
        try:
            # spooling fails client-side (e.g. missing input file) -> HTCondorException
            schedd.spool(result)
            _wait_for_completion(schedd, result.cluster(), timeout)
            schedd.retrieve(constraint)
            ads = sorted(schedd.query(constraint), key=lambda a: a["ProcId"])
        except BaseException:
            # best effort, so a failure here can't replace the reason the job failed
            with contextlib.suppress(htcondor2.HTCondorException):
                schedd.act(htcondor2.JobAction.Remove, constraint)
            raise
        schedd.act(htcondor2.JobAction.Remove, constraint)
        return ads

    # -- lifecycle --------------------------------------------------------
    def _wait_ready(self, timeout: float = 120) -> None:
        """Block until a schedd and a slot are advertised and tokens can be signed.

        Parameters
        ----------
        timeout : float, default 120
            Seconds to wait.

        Raises
        ------
        MiniPoolError
            If the pool isn't ready within `timeout`. The message includes the
            last ``condor_status`` output and the tail of the container's log.
        """
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            schedds = self.container.exec(["condor_status", "-schedd", "-af", "Name"])
            slots = self.container.exec(["condor_status", "-af", "Name"])
            last = (schedds.output + slots.output).decode(errors="replace")
            # output includes stderr, so check the exit codes too
            if all(r.exit_code == 0 and r.output.strip() for r in (schedds, slots)):
                probe = self.container.exec(
                    ["condor_token_create", "-identity", f"probe@{self.uid_domain}"]
                )
                if probe.exit_code == 0:
                    return
            time.sleep(1)
        logs = b"".join(self.container.get_logs()).decode(errors="replace")[-4000:]
        raise MiniPoolError(f"pool not ready after {timeout}s (last: {last!r})\n{logs}")

    def _check_reachable(self, attempts: int = 3) -> None:
        """Check that the pool's port can be reached from this machine.

        Parameters
        ----------
        attempts : int, default 3
            How many times to try connecting, a second apart.

        Raises
        ------
        MiniPoolError
            If ``127.0.0.1:port`` refuses every attempt. This happens when the
            Docker daemon runs on another machine: Docker-in-Docker, a remote
            ``DOCKER_HOST``, or Testcontainers Cloud.

        Notes
        -----
        :meth:`_wait_ready` checks the pool from inside the container, so a
        pool this machine can't reach passes it. Without this check, the
        client's first call would fail with an error that doesn't explain why.
        """
        last: OSError | None = None
        for attempt in range(attempts):
            if attempt:
                time.sleep(1)
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=5):
                    return
            except OSError as exc:
                last = exc
        raise MiniPoolError(
            f"the pool's port is published on the Docker host, but 127.0.0.1:"
            f"{self.port} can't be reached from here ({last}). The Docker daemon "
            "must run on the same machine as the tests; Docker-in-Docker, a "
            "remote DOCKER_HOST and Testcontainers Cloud aren't supported."
        ) from last

    def _prepare_client_dirs(self) -> None:
        """Create the token and log directories that :attr:`env` points at."""
        self.token_dir.mkdir(parents=True, exist_ok=True)
        self.token_dir.chmod(0o700)
        (self.workdir / "log").mkdir(exist_ok=True)


def _wait_for_completion(schedd: Schedd, cluster: int, timeout: float) -> None:
    """Poll the schedd until every proc of a cluster has completed.

    Parameters
    ----------
    schedd : htcondor2.Schedd
        The schedd the cluster was submitted to.
    cluster : int
        The cluster's ``ClusterId``.
    timeout : float
        Seconds to wait.

    Raises
    ------
    MiniPoolError
        If a proc is held (other than while its input is spooled), or the procs
        don't all complete within `timeout`.
    """
    import htcondor2

    constraint = f"ClusterId == {cluster}"
    projection = ["ProcId", "JobStatus", "HoldReason", "HoldReasonCode"]
    deadline = time.monotonic() + timeout
    while True:
        ads = schedd.query(constraint, projection=projection)
        held = [
            a
            for a in ads
            if a["JobStatus"] == htcondor2.JobStatus.HELD
            and a.get("HoldReasonCode") != _HOLD_SPOOLING_INPUT
        ]
        if held:
            raise MiniPoolError(
                f"job {cluster}.{held[0]['ProcId']} held: {held[0].get('HoldReason')}"
            )
        if ads and all(a["JobStatus"] == htcondor2.JobStatus.COMPLETED for a in ads):
            return
        if time.monotonic() > deadline:
            raise MiniPoolError(
                f"cluster {cluster} not done after {timeout}s: "
                f"{[(a['ProcId'], a['JobStatus']) for a in ads]}"
            )
        time.sleep(0.5)


def _start_container(
    image: str,
    attempts: int,
    mounts: Mapping[os.PathLike[str] | str, str],
    env: Mapping[str, str],
) -> tuple[DockerContainer, int]:
    """Start the container, publishing the pool's shared port on 127.0.0.1.

    Parameters
    ----------
    image : str
        Image to run.
    attempts : int
        How many free ports to try. Another process can take a free port
        before the container binds it; that fails the start and is retried.
    mounts : mapping of path-like to str
        Host paths to bind-mount read-write, each at its container path.
    env : mapping of str to str
        Extra environment variables for the container. Must not include
        :data:`_RESERVED_ENV`.

    Returns
    -------
    container : DockerContainer
        The started container.
    port : int
        The host port it was published on.

    Raises
    ------
    docker.errors.APIError
        On a client error that retrying wouldn't fix, such as ``NotFound``
        for an image that doesn't exist.
    MiniPoolError
        If every attempt fails with a server error, such as a port clash.
    """
    import docker.errors
    from testcontainers.core.container import DockerContainer

    # Validate that all the host paths exist before starting the container to
    # prevent silent creation of empty directories.
    for host_path in mounts:
        if not Path(host_path).exists():
            raise FileNotFoundError(f"host path {host_path} doesn't exist")

    last_exc: docker.errors.APIError | None = None
    for _ in range(attempts):
        port = _free_port()
        container = DockerContainer(image).with_kwargs(hostname=HOSTNAME)
        for name, value in env.items():
            container.with_env(name, value)
        container.with_env("_CONDOR_COLLECTOR_PORT", str(port))  # shared port follows
        container.with_env("_CONDOR_TCP_FORWARDING_HOST", "127.0.0.1")
        for host_path, container_path in mounts.items():
            # Docker needs an absolute host path; testcontainers defaults to "ro".
            container.with_volume_mapping(
                Path(host_path).resolve(), container_path, mode="rw"
            )
        # with_bind_ports() can't bind a host IP; docker-py's ports mapping
        # (passed through by start()) can. Keep the pool off external interfaces.
        # (testcontainers types the value as a bare host port, hence the ignore.)
        container.ports[f"{port}/tcp"] = ("127.0.0.1", port)  # type: ignore[assignment]
        try:
            container.start()
        except docker.errors.APIError as exc:
            # best effort: the container may never have been created
            with contextlib.suppress(docker.errors.DockerException):
                container.stop()
            # A host port clash is a server error (500): retry on another port.
            # Client errors, e.g. NotFound (404) for a missing image, won't go away.
            if not exc.is_server_error():
                raise
            last_exc = exc
        else:
            return container, port
    raise MiniPoolError(f"could not start {image}: {last_exc}") from last_exc


@contextlib.contextmanager
def mini_pool(  # noqa: PLR0913
    image: str = DEFAULT_IMAGE,
    *,
    workdir: os.PathLike[str] | str | None = None,
    token_dir: os.PathLike[str] | str | None = None,
    attempts: int = 3,
    mounts: Mapping[os.PathLike[str] | str, str] | None = None,
    env: Mapping[str, str] | None = None,
) -> Generator[MiniPool]:
    """Start a pool in a container, yield it once it's ready, then stop it.

    The client's config is in :attr:`MiniPool.env`. Nothing is applied to this
    process's environment, and ``htcondor2`` isn't imported.

    Parameters
    ----------
    image : str, default DEFAULT_IMAGE
        The ``htcondor/mini`` image to run.
    workdir : path-like, optional
        Host directory for client-side files. Defaults to a temporary
        directory, deleted on exit.
    token_dir : path-like, optional
        Directory for the client's tokens. Defaults to ``workdir/tokens.d``.
    attempts : int, default 3
        How many free host ports to try when starting the container.
    mounts : mapping of path-like to str, optional
        Host paths to bind-mount into the container, read-write, mapped to
        the absolute container path to mount each at, such as
        ``{tmp_path / "config.d": "/etc/condor/config.d/99-test"}``. Relative
        host paths are resolved against the current directory. Each must
        exist. Jobs run as ``submituser``, whose uid generally isn't yours
        on a Linux host, so a mount they write to must be writable by
        everyone, such as a directory with mode ``0o777``.
    env : mapping of str to str, optional
        Extra environment variables for the container, such as
        ``_CONDOR_*`` settings for its daemons. ``_CONDOR_COLLECTOR_PORT``
        and ``_CONDOR_TCP_FORWARDING_HOST`` are set by the pool and can't be
        given.

    Yields
    ------
    MiniPool
        The ready pool. The default user's token is already installed.

    Raises
    ------
    ValueError
        If `env` sets a variable the pool sets itself.
    FileNotFoundError
        If a host path in `mounts` doesn't exist. Nothing is started.
    MiniPoolError
        If the container can't be started, its ``UID_DOMAIN`` can't be read,
        the pool isn't ready in time, or its port can't be reached from this
        machine (the Docker daemon must run on it).
    docker.errors.APIError
        On a Docker client error, such as ``NotFound`` for a missing image.

    Notes
    -----
    Everything started here is cleaned up on exit, however the block ends,
    including by ``KeyboardInterrupt``: the container is stopped and removed,
    and the temporary `workdir`, if one was made, is deleted. A `workdir` or
    `token_dir` you pass is yours and is left in place.
    """
    mounts = mounts or {}
    env = env or {}
    if clash := sorted(_RESERVED_ENV & env.keys()):
        raise ValueError(f"env can't set {', '.join(clash)}: the pool sets them")
    with contextlib.ExitStack() as cleanup:  # unwinds in reverse order
        work_path = Path(
            cleanup.enter_context(tempfile.TemporaryDirectory(prefix="htcondor-mini-"))
            if workdir is None
            else workdir
        )
        token_path = work_path / "tokens.d" if token_dir is None else Path(token_dir)
        container, port = _start_container(image, attempts, mounts, env)
        cleanup.callback(container.stop)

        cmd = ["condor_config_val", "UID_DOMAIN"]
        result = container.exec(cmd)
        output = result.output.decode(errors="replace")
        if result.exit_code != 0:
            raise MiniPoolError(
                f"{' '.join(cmd)!r} exited {result.exit_code}:\n{output}"
            )
        pool = MiniPool(container, port, work_path, output.strip(), token_path)
        pool._wait_ready()
        pool._check_reachable()
        pool._prepare_client_dirs()
        pool.install_token(DEFAULT_USER)
        yield pool


def reload_htcondor_config() -> None:
    """Import ``htcondor2`` if needed, and re-read its config from the environment.

    ``htcondor2`` reads its config when first imported, warning if it finds
    none, and never again on its own. Call this after changing
    ``CONDOR_CONFIG`` or ``_CONDOR_*`` variables, rather than relying on when
    ``htcondor2`` happens to be first imported.

    Notes
    -----
    Reloading discards settings made with ``htcondor2.param[...] = ...``; only
    what the environment describes remains.
    """
    import htcondor2

    htcondor2.reload_config()
