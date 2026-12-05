# pytest-htcondor-mini

pytest fixtures that start a throwaway `htcondor/mini` container for the test
session and point the HTCondor Python bindings at it. Requires Docker, running
on the same machine as the tests: the pool is reached on `127.0.0.1`, so
Docker-in-Docker, a remote `DOCKER_HOST` and Testcontainers Cloud aren't
supported (the pool fixture raises `MiniPoolError` saying so).
Installing the package registers the plugin; no `conftest.py` needed.

## Fixtures

| Fixture | Scope | What it is |
|---|---|---|
| `htcondor_mini` | module | The running pool (`MiniPool`): `submit_and_wait()`, `mint_token()`, `install_token()`, `env`, …, with this process configured for it |
| `htcondor_mini_pool` | session | The same pool, without touching this process's environment or config |
| `collector` | function | `htcondor2.Collector` for the pool |
| `schedd` | function | `htcondor2.Schedd` for the pool; jobs left in the queue are removed afterwards |

One container serves the whole session. HTCondor's config is global to the
process, so `htcondor_mini` applies it per test module: the environment is set
to `CONDOR_CONFIG=ONLY_ENV` plus `_CONDOR_*` variables (no config file), with
the client's tokens in their own pytest temporary directory, and the bindings'
config is reloaded. At the end of the module both are restored. So test modules
that use `htcondor2` without these fixtures keep their own config. Within a
module that uses them, the pool's config applies from the first test that does
until the module ends, so put tests that need other HTCondor config in another
module. Settings made with `htcondor2.param[...] = ...` instead of the
environment are discarded when the config is reloaded.

To use the bindings directly, request a fixture and import `htcondor2` inside
the test:

```python
def test_schedds(htcondor_mini):
    import htcondor2

    assert htcondor2.Collector().query(htcondor2.AdTypes.Schedd)
```

Avoid a module-level `import htcondor2` in test files: if the bindings aren't
installed it fails collection of the whole file, so neither deselecting nor
skipping (below) can help.

## When the pool can't run

Every test that uses these fixtures, directly or through fixtures of your own,
gets the `htcondor_mini` marker. (A test that only asks for one at run time,
with `request.getfixturevalue`, isn't seen; mark it yourself.)

If `htcondor2` can't be imported or Docker isn't running, those tests error,
so a CI run with a broken setup can't pass with them silently skipped. Where
they can't run, such as a machine without Docker, Windows, or a platform
without HTCondor wheels, either:

- leave them out: `pytest -m "not htcondor_mini"`; or
- opt into skipping them: `--htcondor-mini-skip-unavailable`,
  `HTCONDOR_MINI_SKIP_UNAVAILABLE=1`, or in the pytest config
  `htcondor_mini_skip_unavailable = true`. The command-line option beats the
  environment variable, which beats the config (so `=0` turns off a config
  setting for one run).

A `htcondor2` that is installed but fails to import always errors.

## Install

The plugin isn't on PyPI. Install it from the source archive GitHub serves for
a `pytest-htcondor-mini-v<version>` tag; uv builds it from the
`packages/pytest-htcondor-mini` folder inside:

```toml
[dependency-groups]
dev = ["pytest-htcondor-mini", "htcondor>=25"]

[tool.uv.sources]
pytest-htcondor-mini = { url = "https://github.com/tcjennings/htcondor/archive/refs/tags/pytest-htcondor-mini-v1.0.0.tar.gz", subdirectory = "packages/pytest-htcondor-mini" }
htcondor = { url = "<macOS wheel URL from a htcondor-v* release>", marker = "sys_platform == 'darwin'" }
```

To upgrade, change the version in the tag name and run `uv lock`. With pip:
`pip install "pytest-htcondor-mini @ https://github.com/tcjennings/htcondor/archive/refs/tags/pytest-htcondor-mini-v1.0.0.tar.gz#subdirectory=packages/pytest-htcondor-mini"`.

A `git` source would be neater, but this repository uses SHA-256 object IDs,
which uv's git support can't handle yet
([astral-sh/uv#16007](https://github.com/astral-sh/uv/issues/16007)).

HTCondor 25 or later is required; the `htcondor2` bindings in 24.x are
incomplete and not supported. The plugin only depends on `htcondor` on Linux,
where it comes from PyPI. On macOS, list it yourself with a wheel from this
repository's releases, as shown (see the [repository README](../../README.md)).

## Options

Choose the image with `--htcondor-mini-image` or `HTCONDOR_MINI_IMAGE`
(default `htcondor/mini:lts`). For skipping tests when the pool can't run, see
[above](#when-the-pool-cant-run). Disable the plugin with `-p no:htcondor_mini`.
