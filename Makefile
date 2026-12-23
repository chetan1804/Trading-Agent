.PHONY: install test test-db lint format run migrate docker-up docker-down docker-smoke

install:
	uv sync --extra dev

# Needs no services. Tests marked db are skipped unless TEST_DATABASE_URL is set.
test:
	uv run pytest

# Runs the db tests against the Compose PostgreSQL. The trading_test database is
# created, migrated and emptied before each test; the trading database is not touched.
TEST_DATABASE_URL ?= postgresql+asyncpg://trading:trading@localhost:55432/trading_test

test-db:
	TEST_DATABASE_URL=$(TEST_DATABASE_URL) uv run pytest -m db

lint:
	uv run ruff check .

format:
	uv run ruff format .

run:
	uv run uvicorn app.main:app --app-dir backend --reload --port 8001

migrate:
	uv run alembic upgrade head

docker-up:
	docker compose up --build

docker-down:
	docker compose down

docker-smoke:
	python3 scripts/smoke_check.py
