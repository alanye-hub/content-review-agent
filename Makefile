PYTHON ?= python3
VENV := .venv
PY := $(VENV)/bin/python
# Written only after a successful install, so a half-built .venv is retried.
STAMP := $(VENV)/.installed

.PHONY: venv install check-venv test lint evals traces demo

# Create .venv and install the project with dev tools. Safe to re-run.
venv: $(STAMP)

install: venv

$(PY):
	@command -v $(PYTHON) >/dev/null 2>&1 || { \
		echo "Python not found: $(PYTHON)"; \
		echo "Install Python 3.11+ (macOS: brew install python@3.12), then run: make venv PYTHON=python3.12"; \
		exit 1; }
	@$(PYTHON) -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || { \
		echo "$(PYTHON) is $$($(PYTHON) --version 2>&1); this project needs Python 3.11 or newer."; \
		echo "Install one (macOS: brew install python@3.12), then run: make venv PYTHON=python3.12"; \
		exit 1; }
	$(PYTHON) -m venv $(VENV)

$(STAMP): $(PY) pyproject.toml
	$(PY) -m pip install -U pip
	$(PY) -m pip install -e ".[dev]"
	@touch $(STAMP)
	@echo "Ready. Next: make test"

# Every target below runs inside .venv, so there is nothing to activate.
check-venv:
	@test -f $(STAMP) || { echo "No virtualenv yet. Run: make venv  (or: make venv PYTHON=python3.12)"; exit 1; }

test: check-venv
	$(PY) -m pytest

lint: check-venv
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

# The injected run is expected to fail: it shows the graders catch fabrication.
evals: check-venv
	$(PY) -m evals --scripted good
	-$(PY) -m evals --scripted injected

traces: check-venv
	$(PY) scripts/record_traces.py

demo: check-venv
	$(PY) -m review_agent demo --case basic_two_sources --scripted good
