# htcondor (macOS wheels + pytest plugin)

This repository provides two things:

1. **HTCondor Python bindings for macOS.** PyPI only has Linux wheels for
   `htcondor`. A GitHub Actions workflow builds the bindings (`htcondor2`,
   `classad2`, `classad3`) on a macOS arm64 runner and attaches the wheel to a
   release.
2. **`pytest-htcondor-mini`**, a pytest plugin whose fixtures start an
   `htcondor/mini` container for the test session.

> [!NOTE]
> This is a **SHA-256 Git repository**: commit IDs are 64 hex characters, not
> SHA-1's 40. Cloning needs Git 2.42 or newer, and some tools don't support it
> yet. uv can't use it as a `git` dependency
> ([astral-sh/uv#16007](https://github.com/astral-sh/uv/issues/16007)), which is
> why the plugin is installed from a source archive URL instead, and GitHub
> Actions workflows need `actions/checkout` v6 or newer.

> [!WARNING]
> The macOS `htcondor` wheels are for **testing and debugging only, not for
> production use**. They are unofficial builds, not made or supported by the
> HTCondor Project. Use them to develop and test code against HTCondor on a Mac,
> not to run anything that matters.

## Using the macOS wheels from a uv project

Point uv at the release asset, on macOS only (Linux keeps using PyPI). Each
release's notes have this line with its exact URL:

```toml
[project]
dependencies = ["htcondor>=25"]

[tool.uv.sources]
htcondor = { url = "https://github.com/tcjennings/htcondor/releases/download/htcondor-v25.0.15/htcondor-25.0.15-cp310-abi3-macosx_12_0_arm64.whl", marker = "sys_platform == 'darwin'" }
```

`uv lock` records both, the PyPI wheels for Linux and this wheel for macOS, so
one lockfile works on both. To move to another HTCondor version on macOS,
change the URL. The wheel is arm64 only and supports CPython 3.10 and newer
(it is tagged `cp310-abi3`). It only contains the version 2 bindings: `import
htcondor2`, not `import htcondor`.

With pip: `pip install <wheel URL>`.

## The pytest plugin

[`packages/pytest-htcondor-mini`](packages/pytest-htcondor-mini/) provides
fixtures (`htcondor_mini`, `htcondor_mini_pool`, `collector`, `schedd`) that start an
`htcondor/mini` container for the test session. See its
[README](packages/pytest-htcondor-mini/README.md) for the fixtures and how to
install it.

## Releasing

| What | How | Consumers use |
|---|---|---|
| macOS htcondor wheel | run `gh workflow run htcondor-wheels.yml -f version=25.0.15` from `main` | the wheel on release `htcondor-v25.0.15` |
| pytest plugin | bump `version` in `packages/pytest-htcondor-mini/pyproject.toml`, merge to `main`, then push tag `pytest-htcondor-mini-v<version>` | GitHub's source archive of that tag |

The wheel workflow builds `htcondor/htcondor` at tag `v<version>`, smoke-tests
the wheel on Python 3.10, 3.14 and 3.15, and uploads it. Pass `-f replace=true`
to overwrite a wheel already on the release.

The plugin has no build or release step: a tag is all consumers need. The
`Tests` workflow (`.github/workflows/test.yml`) runs the prek hooks and the test
suite on Linux for pushes to `main` and pull requests, and for a pushed plugin
tag it also checks that the tag matches the package version.

## Develop

```sh
make init           # uv sync, and install the .pre-commit-config.yaml hooks (ruff, mypy, actionlint, shellcheck, …) to run on commit
make test           # every package's tests; PYTEST_ARGS="-k roundtrip" to pass pytest arguments
make wheels HTCONDOR_SRC=~/git/htcondor   # build the macOS wheel locally into wheels/
uv build --package pytest-htcondor-mini   # plugin -> dist/ (not needed for releases)
```

This is a [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/):
Python packages live in `packages/`, and share the root's `uv.lock` and `.venv`.
The workspace uses its own released wheel, just as a consumer project would: the
root `pyproject.toml` pins `htcondor==25.0.15`, from PyPI on Linux and from the
`htcondor-v25.0.15` release URL on macOS. To move to another HTCondor version,
change both the pin and the URL, then run `uv lock`.

`htcondor-macos/build.sh` configures and builds the bindings, and
`htcondor-macos/make_wheel.sh` bundles the libraries they need into a delocated
wheel. Both run the same locally and in CI.
