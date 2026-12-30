.PHONY: help sync test lint format type-check all clean

help:
	@echo "make sync        - install dependencies and create .venv"
	@echo "make test        - run tests"
	@echo "make lint        - run ruff checks"
	@echo "make format      - format with ruff"
	@echo "make type-check  - run ty"
	@echo "make all         - lint, format, type-check, test"

sync:
	uv sync --all-groups

test:
	uv run pytest

lint:
	uv run ruff check --fix

format:
	uv run ruff format

type-check:
	uv run ty check

all:
	uv run ruff check
	uv run ruff format --check
	uv run ty check
	uv run pytest

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache .ruff_cache
