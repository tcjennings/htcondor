"""Example tests using the htcondor_mini fixtures."""

from __future__ import annotations

import os
import re
import stat
from typing import TYPE_CHECKING

import pytest
from pytest_htcondor_mini import DEFAULT_USER, MiniPool, MiniPoolError, mini_pool
from pytest_htcondor_mini._pool import _free_port

if TYPE_CHECKING:
    from pathlib import Path

    from htcondor2 import Collector, Schedd

# Tests import htcondor2 in their body, not here: a module-level import fails
# collection if the bindings are missing, instead of letting the fixtures skip.


def test_collector_sees_pool(collector: Collector, htcondor_mini: MiniPool) -> None:
    import htcondor2

    types = {
        ad["MyType"]
        for ad in collector.query(htcondor2.AdTypes.Any, projection=["MyType"])
    }
    assert {"Collector", "Scheduler", "Negotiator", "Machine"} <= types
    assert htcondor_mini.platform[0] == "LINUX"


def test_default_config_points_at_pool(htcondor_mini: MiniPool) -> None:
    import htcondor2

    # bare Collector() uses the session-wide environment set by the fixture
    assert htcondor2.param["COLLECTOR_HOST"] == f"127.0.0.1:{htcondor_mini.port}"
    assert htcondor2.Collector().query(htcondor2.AdTypes.Schedd, projection=["Name"])


def test_config_is_env_only(
    htcondor_mini: MiniPool,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    import htcondor2

    assert os.environ["CONDOR_CONFIG"] == "ONLY_ENV"
    for name, value in htcondor_mini.env.items():
        assert os.environ[name] == value
    # tokens live in their own pytest tmp dir, not under the pool's workdir
    tokens = htcondor_mini.token_dir
    assert tokens.is_relative_to(tmp_path_factory.getbasetemp())
    assert not tokens.is_relative_to(htcondor_mini.workdir)
    assert htcondor2.param["SEC_TOKEN_DIRECTORY"] == str(tokens)
    assert any(p.name.startswith(f"{DEFAULT_USER}-") for p in tokens.iterdir())
    assert stat.S_IMODE(tokens.stat().st_mode) == stat.S_IRWXU


def test_job_roundtrip(htcondor_mini: MiniPool, schedd: Schedd, tmp_path: Path) -> None:
    (tmp_path / "in.txt").write_text("hello from the host\n")
    ads = htcondor_mini.submit_and_wait(
        {
            "executable": "/bin/sh",
            "transfer_executable": "false",
            "arguments": "\"-c 'cat in.txt; id -un; echo $(( $1 * 2 ))' sh $(ProcId)\"",
            "transfer_input_files": "in.txt",
            "output": "out.$(ProcId)",
            "error": "err.$(ProcId)",
        },
        workdir=tmp_path,
        schedd=schedd,
        count=2,
    )
    assert [ad["ExitCode"] for ad in ads] == [0, 0]
    for proc in (0, 1):
        lines = (tmp_path / f"out.{proc}").read_text().splitlines()
        assert lines == ["hello from the host", DEFAULT_USER, str(proc * 2)]


def test_held_job_raises(
    htcondor_mini: MiniPool, schedd: Schedd, tmp_path: Path
) -> None:
    # job runs, but the promised output file never appears -> held on exit
    with pytest.raises(MiniPoolError, match="held"):
        htcondor_mini.submit_and_wait(
            {
                "executable": "/bin/true",
                "transfer_executable": "false",
                "transfer_output_files": "never-written.txt",
            },
            workdir=tmp_path,
            schedd=schedd,
            timeout=60,
        )
    assert not schedd.query("true", projection=["ClusterId"])  # cleaned up


def test_held_job_error_survives_failed_cleanup(
    htcondor_mini: MiniPool,
    schedd: Schedd,
    monkeypatch: pytest.MonkeyPatch,  # after schedd: undone before its teardown
    tmp_path: Path,
) -> None:
    import htcondor2

    def failing_act(*args: object, **kwargs: object) -> None:
        raise htcondor2.HTCondorException("removal failed")

    monkeypatch.setattr(schedd, "act", failing_act)
    # the hold is still what's reported, not the failed removal
    with pytest.raises(MiniPoolError, match="held"):
        htcondor_mini.submit_and_wait(
            {
                "executable": "/bin/true",
                "transfer_executable": "false",
                "transfer_output_files": "never-written.txt",
            },
            workdir=tmp_path,
            schedd=schedd,
            timeout=60,
        )


def test_missing_input_fails_at_spool(
    htcondor_mini: MiniPool, schedd: Schedd, tmp_path: Path
) -> None:
    import htcondor2

    with pytest.raises(
        htcondor2.HTCondorException, match=re.escape("does-not-exist.txt")
    ):
        htcondor_mini.submit_and_wait(
            {
                "executable": "/bin/true",
                "transfer_executable": "false",
                "transfer_input_files": "does-not-exist.txt",
            },
            workdir=tmp_path,
            schedd=schedd,
        )
    assert not schedd.query("true", projection=["ClusterId"])  # cleaned up


def test_read_only_token(htcondor_mini: MiniPool, collector: Collector) -> None:
    import htcondor2

    schedd_ad = collector.query(htcondor2.AdTypes.Schedd)[0]

    # READ needs no authentication in this pool, so it can't show a token works.
    # Instead, the same identity with an unrestricted token is the control: it
    # authenticates as reader and may WRITE...
    full = htcondor2.SecurityContext(token=htcondor_mini.mint_token("reader"))
    ad = htcondor2.ping(schedd_ad, "WRITE", security=full)
    assert ad["AuthorizationSucceeded"]
    assert ad["MyRemoteUserName"] == f"reader@{htcondor_mini.uid_domain}"

    # ...so when the READ-limited token is refused WRITE, its scope is the reason.
    read_only = htcondor2.SecurityContext(
        token=htcondor_mini.mint_token("reader", authz=["READ"])
    )
    with pytest.raises(htcondor2.HTCondorException):
        htcondor2.ping(schedd_ad, "WRITE", security=read_only)


def test_missing_image_is_not_retried(
    htcondor_mini_pool: MiniPool,  # needs htcondor2 and Docker, like the pool tests
    tmp_path: Path,
) -> None:
    import docker.errors

    # a client error: raised from the first attempt, not wrapped in MiniPoolError
    with (
        pytest.raises(docker.errors.NotFound),
        mini_pool("htcondor/mini:no-such-tag", workdir=tmp_path),
    ):
        pass


def _assert_cleaned_up(pool: MiniPool) -> None:
    import docker.errors

    assert not pool.workdir.exists()  # the temporary workdir mini_pool made
    with pytest.raises(docker.errors.NotFound):  # container stopped and removed
        pool.container.get_wrapped_container().reload()


def test_mini_pool_cleans_up(htcondor_mini_pool: MiniPool) -> None:
    with mini_pool() as pool:
        assert pool.workdir.is_dir()
    _assert_cleaned_up(pool)


def test_mini_pool_cleans_up_when_interrupted(
    htcondor_mini_pool: MiniPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ctrl-C while waiting for the pool: not an Exception, but still cleaned up.
    started: list[MiniPool] = []

    def interrupted(self: MiniPool, timeout: float = 120) -> None:
        started.append(self)
        raise KeyboardInterrupt

    monkeypatch.setattr(MiniPool, "_wait_ready", interrupted)
    with pytest.raises(KeyboardInterrupt), mini_pool():
        pass
    (pool,) = started
    _assert_cleaned_up(pool)


def test_unreachable_pool_raises(
    htcondor_mini_pool: MiniPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As when the Docker daemon is on another machine: the pool is up inside the
    # container, but nothing answers on 127.0.0.1:port here.
    started: list[MiniPool] = []
    real_wait_ready = MiniPool._wait_ready

    def wait_ready(self: MiniPool, timeout: float = 120) -> None:
        started.append(self)
        real_wait_ready(self, timeout)
        self.port = _free_port()  # nothing listens there

    monkeypatch.setattr(MiniPool, "_wait_ready", wait_ready)
    with pytest.raises(MiniPoolError, match="same machine"), mini_pool():
        pass
    (pool,) = started
    _assert_cleaned_up(pool)


def _config_val(pool: MiniPool, name: str) -> str:
    result = pool.container.exec(["condor_config_val", name])
    assert result.exit_code == 0, result.output
    return result.output.decode().strip()


def test_mini_pool_mounts_and_env(
    htcondor_mini_pool: MiniPool,  # needs htcondor2 and Docker, like the pool tests
    tmp_path: Path,
) -> None:
    config = tmp_path / "99-test"
    config.write_text("MINI_POOL_FROM_MOUNT = mounted\n")
    with mini_pool(
        workdir=tmp_path,
        mounts={config: "/etc/condor/config.d/99-test"},
        env={"_CONDOR_MINI_POOL_FROM_ENV": "from-env"},
    ) as pool:
        assert _config_val(pool, "MINI_POOL_FROM_MOUNT") == "mounted"
        assert _config_val(pool, "MINI_POOL_FROM_ENV") == "from-env"


def test_mini_pool_rejects_reserved_env(tmp_path: Path) -> None:
    # checked before any container is started, so this needs no Docker
    with (
        pytest.raises(ValueError, match="_CONDOR_COLLECTOR_PORT"),
        mini_pool(workdir=tmp_path, env={"_CONDOR_COLLECTOR_PORT": "9618"}),
    ):
        pass


def test_mini_pool_rejects_missing_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from testcontainers.core.container import DockerContainer

    # Docker would create a missing bind-mount source as an empty directory.
    # The check runs before any container starts, so this needs no Docker.
    def no_start(self: DockerContainer) -> None:
        pytest.fail("container started despite a missing mount source")

    monkeypatch.setattr(DockerContainer, "start", no_start)
    missing = tmp_path / "absent" / "config.d"
    with (
        pytest.raises(FileNotFoundError, match=re.escape(str(missing))),
        mini_pool(workdir=tmp_path, mounts={missing: "/etc/condor/config.d/99"}),
    ):
        pass
    assert not (tmp_path / "absent").exists()


def test_mini_pool_mount_at_same_path_is_writable(
    htcondor_mini_pool: MiniPool,  # needs htcondor2 and Docker, like the pool tests
    tmp_path: Path,
) -> None:
    # Resolved, so the container path is the real one (macOS tmp is a symlink).
    shared = (tmp_path / "shared.txt").resolve()
    shared.touch()
    shared.chmod(0o666)  # submituser's uid needn't match the host user's
    with mini_pool(workdir=tmp_path, mounts={shared: str(shared)}) as pool:
        result = pool.container.get_wrapped_container().exec_run(
            ["sh", "-c", 'id -un > "$0"', str(shared)], user=DEFAULT_USER
        )
        assert result.exit_code == 0, result.output
    assert shared.read_text() == f"{DEFAULT_USER}\n"


def test_mini_pool_dir_mount_at_same_path_is_writable(
    htcondor_mini_pool: MiniPool,  # needs htcondor2 and Docker, like the pool tests
    tmp_path: Path,
) -> None:
    # Resolved, so the container path is the real one (macOS tmp is a symlink).
    shared = (tmp_path / "shared").resolve()
    shared.mkdir()
    shared.chmod(0o777)  # submituser's uid needn't match the host user's
    with mini_pool(workdir=tmp_path, mounts={shared: str(shared)}) as pool:
        result = pool.container.get_wrapped_container().exec_run(
            ["sh", "-c", 'id -un > "$0/created.txt"', str(shared)],
            user=DEFAULT_USER,
        )
        assert result.exit_code == 0, result.output
    assert [p.name for p in shared.iterdir()] == ["created.txt"]
    assert (shared / "created.txt").read_text() == f"{DEFAULT_USER}\n"
