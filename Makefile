BUILD_PYTHON ?= 3.15
HTCONDOR_SRC ?= ../htcondor
PYTEST_ARGS ?=

# make compares mtimes, and uv sync doesn't update .venv's own, so the venv
# is tracked by a stamp file that the recipe touches.
VENV_STAMP := .venv/.synced
# Where git looks for the pre-commit hook (follows worktrees and core.hooksPath).
PRE_COMMIT_HOOK := $(shell git rev-parse --git-path hooks/pre-commit 2>/dev/null || echo .git/hooks/pre-commit)

$(VENV_STAMP): uv.lock
	uv sync --frozen
	touch $@

# Installed once; prek prepares any hook environments a later .pre-commit-config.yaml adds
# on its next run.
$(PRE_COMMIT_HOOK): | $(VENV_STAMP)
	uv run --frozen prek install --prepare-hooks

.PHONY: init
init: $(VENV_STAMP) $(PRE_COMMIT_HOOK)

.PHONY: lint
lint: $(VENV_STAMP)
	uv run --frozen prek run --all-files

.PHONY: test
test: $(VENV_STAMP)
	uv run --frozen pytest $(PYTEST_ARGS)

.PHONY: wheels
wheels:
	htcondor-macos/build.sh "$$(uv python find $(BUILD_PYTHON))" $(HTCONDOR_SRC) wheels

.PHONY: clean
clean:
	rm -rf .venv htcondor-macos/work
