.PHONY: install test lint format run check docker-build clean

PYTHON ?= python3
VENV ?= .venv
BIN := $(VENV)/bin
RUN_PY := $(if $(wildcard $(BIN)/python),$(BIN)/python,$(PYTHON))

install:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install --upgrade pip
	$(BIN)/python -m pip install -e ".[dev]"

test:
	$(RUN_PY) -m pytest -q

lint:
	$(RUN_PY) -m ruff check .

format:
	$(RUN_PY) -m ruff format .

run:
	$(RUN_PY) main.py

check:
	$(RUN_PY) main.py --check

docker-build:
	docker compose build

clean:
	rm -rf .pytest_cache .ruff_cache build dist *.egg-info
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
