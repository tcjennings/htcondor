BUILD_PYTHON ?= 3.15
HTCONDOR_SRC ?= ../htcondor
PY_VENV := .venv/
PYTEST_ARGS ?=
UV_LOCKFILE := uv.lock

$(PY_VENV): $(UV_LOCKFILE)
	uv sync --frozen

.PHONY: init
init: $(PY_VENV)

.PHONY: test
test: $(PY_VENV)
	uv run --frozen pytest $(PYTEST_ARGS)

.PHONY: wheels
wheels:
	htcondor-macos/build.sh "$$(uv python find $(BUILD_PYTHON))" $(HTCONDOR_SRC) wheels

.PHONY: clean
clean:
	rm -rf $(PY_VENV) htcondor-macos/work
