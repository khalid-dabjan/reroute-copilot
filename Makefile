.PHONY: up down check seed approve inspect eval-retrieval

# Create a local .env from the example on first use. Never overwrites an existing one.
.env:
	cp .env.example .env

up: .env
	docker compose up --build

down:
	docker compose --profile inspect down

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
	docker compose run --rm --build --no-deps backend sh -c "alembic upgrade head && python -m app.policy.ingest && python -m app.db.seed"

# Dev only: approve one write so it can be tried in the Inspector. Newest run unless --run.
#   make approve ARGS="--booking ABC123 --flight FCR103"
#   make approve ARGS="--booking ABC123 --hotel AUH-AIRPORT --rooms 1"
approve: .env
	docker compose up --detach --wait db
	docker compose run --rm --build --no-deps backend python -m app.db.dev_approve $(ARGS)

# Start the MCP server and the MCP Inspector, then print a link that connects to it.
inspect: .env
	@token=$$(openssl rand -hex 16); \
	MCP_INSPECTOR_API_TOKEN=$$token docker compose --profile inspect up --detach --build --wait mcp inspector && \
	echo "" && \
	echo "MCP Inspector: http://localhost:6274/?serverUrl=http%3A%2F%2Fmcp%3A8001%2Fmcp&transport=http&autoConnect=$$token&MCP_INSPECTOR_API_TOKEN=$$token"

# Retrieval quality on the frozen question set: recall@5 and MRR for vector, text and combined.
# Local and free (local embedding model, no LLM). Ingests the policies first.
eval-retrieval: .env
	docker compose up --detach --wait db
	cd backend && uv run alembic upgrade head
	cd backend && uv run python -m evals.retrieval.run
