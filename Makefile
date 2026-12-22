.PHONY: up down check seed

# Create a local .env from the example on first use. Never overwrites an existing one.
.env:
	cp .env.example .env

up: .env
	docker compose up --build

down:
	docker compose down

frontend/node_modules/.package-lock.json: frontend/package-lock.json
	cd frontend && npm ci

check: .env frontend/node_modules/.package-lock.json
	docker compose up --detach --wait db
	cd backend && uv sync --locked
	cd backend && uv run ruff check .
	cd backend && uv run ruff format --check .
	cd backend && uv run mypy
	cd backend && uv run pytest
	cd frontend && npm run typecheck
	cd frontend && npm run lint

seed: .env
	docker compose up --detach --wait db
	docker compose run --rm --build --no-deps backend sh -c "alembic upgrade head && python -m app.db.seed"
