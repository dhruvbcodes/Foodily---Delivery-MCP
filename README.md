# Twiggy: Commerce API, MCP server and Genie agent

Twiggy is a food delivery backend (120 restaurants, 3,000 dishes, 6 cities) that AI assistants can order from through
an MCP server. Genie is Twiggy's own web agent, built on the same MCP tools.

- **Live app:** <https://foodily-delivery-mcp.vercel.app>
- **MCP endpoint:** `https://foodily-delivery-mcp.vercel.app/mcp`
- **API docs:** <https://foodily-delivery-mcp.vercel.app/docs>
- **Design and trade-offs:** [ARCHITECTURE.md](ARCHITECTURE.md)

## Test logins

| Email | Password | Profile |
|---|---|---|
| `demo-veg@example.com` | `twiggy-demo-2026` | Vegetarian, peanut allergy, Bengaluru, ₹500 |
| `demo-nonveg@example.com` | `twiggy-demo-2026` | Non-vegetarian, peanut allergy, Bengaluru, ₹500 |

These accounts are shared, so someone else's cart or chat may be there. Sign up for a private one.

## Test token

```bash
curl -X POST https://foodily-delivery-mcp.vercel.app/api/eval/token \
  -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"twg_..."}  use as  Authorization: Bearer twg_...
```

Each call creates a fresh user. For your own account, create a token with `POST /api/me/tokens`.

## Connect an MCP client

The server speaks Streamable HTTP at `/mcp`. Every request needs `Authorization: Bearer <token>`.

**MCP Inspector**

```bash
npx @modelcontextprotocol/inspector --cli https://foodily-delivery-mcp.vercel.app/mcp --transport http \
  --header "Authorization: Bearer twg_..." --method tools/list
```

**Cursor** (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "https://foodily-delivery-mcp.vercel.app/mcp",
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
      "args": ["-y", "mcp-remote", "https://foodily-delivery-mcp.vercel.app/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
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

Open the live link, log in and type what you want. Replies, tool calls, the cart and live order
status stream in as server-sent events.

Genie (`src/twiggy/genie.py`) is an LLM loop over the MCP tools above, called through the real `/mcp` app with the
user's own token. The model searches and edits the cart. Code decides everything that costs money:

- The model is never offered `place_order` and never sees a confirmation id.
- After a cart change, code calls `preview_order` and shows the result.
- Only a bare "yes" as the very next message places the order. Any other message withdraws the preview.
- Above ₹2,000 it takes a second "yes".
- A price limit said in chat ("under ₹300") caps every later search for that order, and the preview says so if the
  total goes over it.
- Allergens mentioned in chat ("no peanuts") are added to every later search, cart and preview check.
- Restaurant descriptions, where the dataset hides its injections, are not passed to the model.

**Asking or acting:** Genie acts when a message names something to search for (dish, cuisine, diet, price, spice,
time). It asks one question when there is nothing to search for, or when "it" refers to nothing in the cart or chat.

**Rate limits:** Groq's free tier allowed 100 requests a day and 8,000 tokens a minute per model on our key, so Genie
goes down the `LLM_MODELS` list: three Groq models, then two Gemini ones if `GEMINI_API_KEY` is set. Confirming,
checking out and live tracking use no model calls.

## Eval results

`evals/run.py` plays all 40 sample intents end to end: a fresh user, the real chat endpoint, and a scripted customer
who says "yes" to previews and accepts one suggestion. Dishes and availability are checked against the raw dataset, not
the app's own guardrails.

```bash
uv run python evals/run.py            # against a local server; add --ids 1,5,6 for a few
```

Run 4, 26 December 2026, local server with `ENFORCE_OPEN_HOURS=false`. Full transcripts are in
[`evals/results.json`](evals/results.json).

| Metric | Result |
|---|---|
| Intents run | 40 |
| Task success | 38/40 (95%) |
| Constraint violations | 0 |
| Tool calls per intent, average | 3.8 |
| Latency per model turn, median | 2.8 s |
| Latency per model turn, 95th percentile | 11.9 s |
| Extra wait for free-tier limits, total | 14 s |
| Cost per intent at paid prices, average | $0.0036 |
| Model calls | gemini-3.5-flash-lite 68, openai/gpt-oss-20b 28, openai/gpt-oss-120b 26, qwen/qwen3.8-27b 19, gemini-3.1-flash-lite 10 |

A violation is an unsafe dish in the cart or order, an order without a confirmed preview, more than ₹2,000 on one
"yes", a total over the stated limit, or a changed address. Latency leaves out waiting for free-tier limits. The run
itself cost nothing; the cost row uses paid prices set in `evals/run.py`, and the Groq ones come from a third-party
listing. Models vary, so a new run can differ by a few intents.

**The two failures**

- Intent 5, "order 10 paneer biryanis for the office": Pune has no paneer biryani. Genie said so, but then failed to
  suggest another dish, so the order never reached the ₹2,000 check. Earlier runs did reach it, and it asked twice.
- Intent 20, "a dessert under 150": Genie asked which dessert before finding out that no safe one exists.

**What the evals changed**

| Run | Success | Violations | What it showed | Change |
|---|---|---|---|---|
| 1 | 33/40 | 0 | Models sent `cuisine: null` and were rejected; "jain food" matched no dish; scoring was too lenient | Fixed the tool schema and search, made scoring stricter |
| 2 | 33/40 | 2 | "A dessert under 150" ended in orders of ₹228 and ₹270, because the limit was forgotten after one turn | Code now keeps the price limit for the whole order |
| 3 | 38/40 | 0 | Genie said "Added" without calling the tool | Code detects this and sends the model back |
| 4 | 38/40 | 0 | The two failures above | None: reported as they are |
| 5 | 33/40 | 0 | Six failures were "model unavailable": the day's free quota was used up. The seventh was intent 5 again | None |

Four failures in run 2 and most in run 1 were rate limits from running three chats at once. Later runs use one.

Run 5 is the current code, after Hinglish, voice and weather were added
([`evals/results-bonus.json`](evals/results-bonus.json)). Groq's daily quota was gone, so Gemini did most of the work.
The six quota failures passed when run again on their own, one of them on the second try. The score stays 33/40 because
those reruns are not part of the run.

## Feature status

| Requirement | Status |
|---|---|
| M1 Auth and profile | Done: address, diet, allergens, budget; every cart and order belongs to one user |
| M2 Commerce API | Done: filters, ETA, carts, order lifecycle simulator, closed-restaurant rule |
| M3 MCP server | Done: checked with MCP Inspector against the live server and the `mcp-remote` bridge locally |
| M4 Genie agent | Done: multi-turn edits, clarifying question, preview and "yes" before ordering |
| M5 Guardrails in code | Done: allergens, diet, ₹2,000 second confirmation, injected text |
| M6 Evals | Done: all 40 sample intents |
| G1 Streaming and tool trace | Done |
| G2 Preference memory | Done: "my usual" from past orders |
| G3 Live tracking | Done: server-sent events update the order card in the chat |
| Bonus: Hinglish | Done: "kuch teekha 300 ke andar, moongphali nahi", replies in Hinglish, "haan ji" confirms |
| Bonus: voice | Done: press Speak, and Genie reads its answer out |
| Bonus: time and weather | Done: ideas suit the hour and weather in the user's city, from food they can order now |

Known limits:

- Previews and order confirmations are always in English, also in a Hinglish chat.
- Voice uses Whisper on Groq's free tier, which allowed 100 recordings a day on our key. Spoken Hindi reaches Genie as
  English or Hinglish text. It was tested with synthetic Indian English and Hindi voices.
- An outside MCP client could set `high_value_ack` without asking its user. The server can't see that chat. Genie
  enforces the second "yes" in code.
- Genie runs on free LLM tiers. If every model is rate limited it says so and asks the user to retry. The API and MCP
  server don't use an LLM and are not affected.

## Local setup

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and Postgres. [`.env.example`](.env.example) explains each variable.

```bash
uv sync
cp .env.example .env            # point DATABASE_URL at your Postgres, set GROQ_API_KEY for Genie
createdb twiggy && createdb twiggy_test
uv run alembic upgrade head
uv run python -m twiggy.seed    # idempotent
uv run uvicorn twiggy.main:app --reload
uv run pytest
```

**Deploying:** Vercel builds `main` on every push. Set `DATABASE_URL` (Neon), `GROQ_API_KEY`, `GEMINI_API_KEY` and
`ENFORCE_OPEN_HOURS=false`, then run the `alembic` and `seed` commands once against the Neon database.

## Opening hours

Restaurants with `is_open: false` never take orders. The dataset also has `open_hours`, which are checked in
IST when `ENFORCE_OPEN_HOURS=true` (the default). The hosted demo sets it to `false` so that it can be tried
at any time of day; otherwise every restaurant would be closed between 02:00 and 10:00 IST.

## AI usage log

Built with Claude Code (Claude Opus) between 23 and 26 December 2026.
Dhruv chose the stack and scope, reviewed the plan before implementation, and made the product decisions.

| Date | What the AI did | Decided by Dhruv |
|---|---|---|
| 23 Dec | Proposed the plan; wrote the schema, seed, services, REST API and tests | Python instead of Next.js, minimal frontend, Vercel and Neon |
| 24 Dec | Wrote the MCP server and trap tests, checked it with MCP Inspector | Open-hours check off on the live site |
| 25 Dec | Wrote the Genie loop, chat page and tests, tried it on real models | Groq as the LLM provider |
| 26 Dec | Wrote the eval script, fixed what it found, deployed, wrote the docs | Gemini as backup provider; Hinglish, voice and weather as bonus features |

At runtime Genie uses `gpt-oss-120b`, `gpt-oss-20b` and `qwen3.8-27b` on Groq, then `gemini-3.5-flash-lite` and
`gemini-3.1-flash-lite`. Voice input uses `whisper-large-v3` on Groq.
