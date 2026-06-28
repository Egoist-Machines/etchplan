.PHONY: help test lint build figures

help:
	uv run etch --help

test:
	uv run --extra dev --extra mcp pytest

lint:
	uv run --extra dev ruff check .

build:
	uv build

figures:
	uv run python examples/cost_model/break_even.py
	uv run python examples/figures/solve_rates.py
