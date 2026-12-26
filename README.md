# Twiggy: Commerce API, MCP server and Genie agent

Twiggy is a food delivery backend (120 restaurants, 3,000 dishes, 6 cities) exposed to AI assistants
through an MCP server, plus Genie, Twiggy's own ordering agent.

> Work in progress. Full docs, architecture and eval results will land here.

## Stack

Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, Postgres (Neon in production), official `mcp` Python SDK,
Groq through the `openai` SDK. The web page is plain HTML, CSS and JavaScript with no build step.

## Local setup

```bash
uv sync
cp .env.example .env            # point DATABASE_URL at your Postgres, set GROQ_API_KEY for Genie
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

## Genie

Open <http://localhost:8000>, create an account and type what you want. Replies, tool calls, the cart and live order
status stream in as server-sent events.

Genie (`src/twiggy/genie.py`) is an LLM loop over the MCP tools above, called through the real `/mcp` app with the
user's own token. The model searches and edits the cart. Code decides everything that costs money:

- The model is never offered `place_order` and never sees a confirmation id.
- After a cart change, code calls `preview_order` and shows the result.
- Only a bare "yes" as the very next message places the order. Any other message withdraws the preview.
- Above ₹2,000 it takes a second "yes".
- Allergens mentioned in chat ("no peanuts") are added to every later search, cart and preview check.
- Restaurant descriptions, where the dataset hides its injections, are not passed to the model.

**Asking or acting:** Genie acts when a message names something to search for (dish, cuisine, diet, price, spice,
time). It asks one question when there is nothing to search for, or when "it" refers to nothing in the cart or chat.

**Rate limits:** Groq's free tier allowed 100 requests a day and 8,000 tokens a minute per model on our key, so Genie
goes down the `LLM_MODELS` list: three Groq models, then two Gemini ones if `GEMINI_API_KEY` is set. Confirming,
checking out and live tracking use no model calls.

## Opening hours

Restaurants with `is_open: false` never take orders. The dataset also has `open_hours`, which are checked in
IST when `ENFORCE_OPEN_HOURS=true` (the default). The hosted demo sets it to `false` so that it can be tried
at any time of day; otherwise every restaurant would be closed between 02:00 and 10:00 IST.
