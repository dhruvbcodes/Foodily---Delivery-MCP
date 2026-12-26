# Architecture

One FastAPI app serves the REST API, the MCP server and Genie. All three go through the same service layer, so a rule
is written once and nobody can go around it.

```mermaid
flowchart LR
  subgraph clients [Clients]
    browser[Genie web page]
    assistant[Claude, Cursor, MCP Inspector]
  end
  subgraph app [FastAPI app on Vercel]
    chat["/api/chat<br>Genie agent"]
    rest["/api<br>REST"]
    mcp["/mcp<br>MCP server"]
    services["Services and guardrails<br>catalogue, cart, orders"]
  end
  llm[Groq, then Gemini]
  db[(Postgres on Neon)]

  browser -- SSE --> chat
  browser --> rest
  assistant -- bearer token --> mcp
  chat -- user's own token --> mcp
  chat <--> llm
  rest --> services
  mcp --> services
  services --> db
```

| Module | Role |
|---|---|
| `services/` | Search, carts, orders, users. Every rule is enforced here |
| `guardrails.py` | Diet, allergen and injection checks; reads allergens, diets and price limits from chat text |
| `mcp_server.py` | Typed MCP tools, thin wrappers over the services |
| `genie.py`, `llm.py` | Agent loop and confirmation gate; model fallback |
| `moment.py` | Time and weather for suggestions, from Open-Meteo. Only the city centre is sent, never the address |
| `api/` | REST routes, chat stream, order event stream |
| `static/` | The web page: plain HTML, CSS and JavaScript |

## Data model

```mermaid
erDiagram
  users ||--o{ auth_tokens : has
  users ||--o| carts : has
  users ||--o| conversations : has
  users ||--o{ order_confirmations : previews
  users ||--o{ orders : places
  restaurants ||--o{ dishes : serves
  carts ||--o{ cart_items : contains
  dishes ||--o{ cart_items : "added as"
  order_confirmations ||--o| orders : "used once by"
  orders ||--o{ order_events : logs
```

- **Tokens** are random and stored only as SHA-256 hashes. Passwords use bcrypt. Five login tries per email and network
  address are allowed every 5 minutes, so guessing is slow but a stranger can't lock out the real owner.
- **A cart** holds one restaurant's dishes and has a `version` that goes up on every change.
- **An order confirmation** is tied to one user and one cart version. It works once and expires after 10 minutes.
- **An order** copies its lines, prices and delivery address, so later profile or menu changes don't alter it.
- **A conversation** holds the chat and the preview waiting for a "yes". It is on the server so a client can't forge it.

## Placing an order

```mermaid
sequenceDiagram
  actor User
  participant Genie as Genie (code)
  participant LLM
  participant MCP as MCP server
  User->>Genie: something spicy under ₹300, no peanuts
  Genie->>LLM: message, profile, cart, tools without place_order
  LLM->>Genie: search_restaurants, then add_to_cart
  Genie->>MCP: same calls, plus the stated allergens and price limit
  Genie->>MCP: preview_order
  MCP-->>Genie: total and confirmation id
  Genie-->>User: preview, say "yes" to place it
  User->>Genie: yes
  Genie->>MCP: place_order with the confirmation id
  MCP-->>User: order placed, status updates follow
```

**Why the confirmation id lives in code.** A model can be talked into "just placing the order", and the dataset has
restaurant descriptions that try. `place_order` needs an unguessable id that only `preview_order` issues, for this user
and this exact cart. In Genie the model never sees that id or the `place_order` tool. The user's "yes" is matched in
code, and only counts as a reply to a preview.

**Asking or acting.** The prompt gives the rule: act when the message names something to search for, ask one question
when it doesn't. Code adds one safeguard: if Genie's reply asks something, the next "yes" can't place an order.

## Guardrails

| Risk | What stops it |
|---|---|
| Allergen or diet conflict | Search and menus hide unsafe dishes. Adding, previewing and placing check again |
| Allergen or price limit mentioned only in chat | Code extracts it and applies it to later tool calls, whatever the model sends |
| Loosening the diet by request | Of the profile diet and the stated diet, the stricter one wins |
| Large order by accident | Above ₹2,000 `place_order` needs a second acknowledgement |
| Instructions hidden in descriptions | Matching sentences are removed and the restaurant is flagged. Genie's model never gets descriptions |
| Redirected delivery | The address always comes from the profile. No tool accepts one |
| Model says "added" without doing it | Code notices that no cart tool ran and sends the model back |

## Trade-offs

- **Order status is computed from elapsed time**, not by a background worker. It suits serverless hosting and can't
  stall. The status in the database is only updated when someone reads the order.
- **Genie calls `/mcp` inside the process.** It uses the real protocol, schemas and token check without a network hop.
  The agent and the MCP server therefore scale together.
- **A hand-written agent loop** instead of a framework. The confirmation gate is easier to read and test when it is
  ordinary code. The cost is maintaining the streaming and fallback code.
- **Several small free models** instead of one strong one. This keeps the demo alive under free-tier limits, but wording
  varies between models. That is why the money and safety rules don't depend on them.
- **Injection filtering uses patterns.** A new phrasing could get past them. The confirmation id, dish checks and fixed
  address still hold when it does.
- **Chat phrases are read with patterns too**, in English and Hinglish. The profile is the dependable place for an
  allergy.
- **Speech becomes ordinary chat text.** Every guardrail therefore applies to it, and a misheard word can at worst
  change the cart: placing the order still needs a "yes" to a preview. Silence is dropped using Whisper's own score,
  because it invents words for it.
- **Plain JavaScript page** with no build step. It is quick to load and easy to change, but a larger UI would want React.
- **Search filters in Python** after loading one city's restaurants. That is fast at 3,000 dishes and would move into SQL
  for a bigger catalogue.
