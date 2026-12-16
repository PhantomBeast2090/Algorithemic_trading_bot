.PHONY: install lint type test check compose-up compose-down

install:
	pip install -e ".[dev]"

lint:
	ruff check agents backend backtesting broker risk strategies tests

type:
	mypy agents backend backtesting broker risk strategies

test:
	pytest

check: lint type test

compose-up:
	docker compose up --build

compose-down:
	docker compose down
