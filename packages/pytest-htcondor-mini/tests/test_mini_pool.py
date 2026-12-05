"""Example tests using the htcondor_mini fixtures."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pytest_htcondor_mini import MiniPool, MiniPoolError

if TYPE_CHECKING:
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
    assert (tokens / "submituser").is_file()
    assert tokens.stat().st_mode & 0o777 == 0o700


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
        assert lines == ["hello from the host", "submituser", str(proc * 2)]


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


def test_missing_input_fails_at_spool(
    htcondor_mini: MiniPool, schedd: Schedd, tmp_path: Path
) -> None:
    import htcondor2

    with pytest.raises(htcondor2.HTCondorException, match="does-not-exist.txt"):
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

    token = htcondor_mini.create_token("reader", authz=["READ"])
    schedd_ad = collector.query(htcondor2.AdTypes.Schedd)[0]
    ctx = htcondor2.SecurityContext(token=token)

    assert htcondor2.ping(schedd_ad, "READ", security=ctx)["AuthorizationSucceeded"]
    with pytest.raises(htcondor2.HTCondorException):
        htcondor2.ping(schedd_ad, "WRITE", security=ctx)
