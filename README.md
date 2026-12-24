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

Everyone else can sign up (`POST /api/auth/signup`) and create a personal token with `POST /api/me/tokens`.

## Connect an MCP client

The server speaks Streamable HTTP at `/mcp`. Every request needs `Authorization: Bearer <token>`.

**MCP Inspector**

```bash
npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http \
  --header "Authorization: Bearer twg_..." --method tools/list
```

**Cursor** (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer twg_..." }
    }
  }
}
```

**Claude Desktop** (`claude_desktop_config.json`, through the `mcp-remote` bridge)

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:8000/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
      "env": { "TWIGGY_AUTH": "Bearer twg_..." }
    }
  }
}
```

### Tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Open restaurants in the user's city with their best matching dishes |
| `get_menu` | One restaurant's menu, without dishes unsafe for the user |
| `add_to_cart` | Add a dish; refused on a diet, allergen or closed-restaurant conflict |
| `update_cart_item` | Change a quantity; 0 removes the dish |
| `view_cart` | Cart lines, total and ETA |
| `preview_order` | Final price and a `confirmation_id` (single use, expires in 10 minutes) |
| `place_order` | Needs that `confirmation_id`; above ₹2,000 it also needs `high_value_ack` |
| `track_order` | Status and timeline, latest order by default |
| `cancel_order` | Possible until the restaurant starts preparing |

A refused call returns `isError: true` with a stable code, for example `ALLERGEN_CONFLICT: ...`.

## Opening hours

Restaurants with `is_open: false` never take orders. The dataset also has `open_hours`, which are checked in
IST when `ENFORCE_OPEN_HOURS=true` (the default). The hosted demo sets it to `false` so that it can be tried
at any time of day; otherwise every restaurant would be closed between 02:00 and 10:00 IST.
