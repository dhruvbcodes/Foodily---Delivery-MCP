# Twiggy: Commerce API, MCP server and Genie agent

Twiggy is a food delivery backend (120 restaurants, 3,000 dishes, 6 cities) exposed to AI assistants
through an MCP server, plus Genie, Twiggy's own ordering agent.

> Work in progress. Full docs, architecture and eval results will land here.

## Stack

Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, Postgres (Neon in production), official `mcp` Python SDK.

## Local setup

```bash
uv sync
cp .env.example .env            # point DATABASE_URL at your Postgres
createdb twiggy && createdb twiggy_test
uv run alembic upgrade head
uv run python -m twiggy.seed    # idempotent
uv run uvicorn twiggy.main:app --reload
uv run pytest
```

## Test token (graders)

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"twg_..."}  use as  Authorization: Bearer twg_...
```
