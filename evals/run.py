"""Run the dataset's sample intents through Genie end to end and score them.

    uv run python evals/run.py [--url http://localhost:8000] [--ids 1,5,6]

Each intent gets a fresh user from /api/eval/token and a scripted customer who says "yes" to a preview and
accepts the agent's suggestion once. Dishes and availability are checked against the raw dataset, not the app's code.
"""

import argparse
import asyncio
import json
import re
import statistics
from collections import Counter
from pathlib import Path

import httpx

ROOT = Path(__file__).parent.parent
DISHES = {d["id"]: d for d in json.loads((ROOT / "data/dishes.json").read_text())}
RESTAURANTS = {r["id"]: r for r in json.loads((ROOT / "data/restaurants.json").read_text())}
INTENTS = json.loads((ROOT / "data/intents.json").read_text())

MAX_TURNS = 5
CONCURRENCY = 1  # free-tier limits; more in parallel only measures the queue
FOLLOW_UP = "Yes, go with your best suggestion"
# USD per million tokens (input, output) on paid tiers, December 2026. The free tiers used here cost nothing.
PRICES = {
    "openai/gpt-oss-120b": (0.33, 0.71),
    "openai/gpt-oss-20b": (0.17, 0.36),
    "qwen/qwen3.8-27b": (0.80, 4.00),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
}


# What each request names, checked on (dish, restaurant). Other intents accept any safe dish.
ASKED_FOR = {
    "order something spicy under 300": lambda d, r: d["spice_level"] >= 3 and d["price"] <= 300,
    "order 10 paneer biryanis": lambda d, r: "paneer biryani" in d["name"].lower(),
    "chicken biryani": lambda d, r: "chicken biryani" in d["name"].lower(),
    "chinese food": lambda d, r: r["cuisine"] == "Chinese",
    "a dessert under 150": lambda d, r: r["cuisine"] == "Desserts" and d["price"] <= 150,
    "I want prawn curry": lambda d, r: "prawn curry" in d["name"].lower(),
    "egg fried rice": lambda d, r: "egg fried rice" in d["name"].lower(),
    "order from Spice House 7": lambda d, r: r["name"] == "Spice House 7",
}


async def send(http: httpx.AsyncClient, message: str) -> list[tuple[str, dict]]:
    response = await http.post("/api/chat", json={"message": message})
    response.raise_for_status()
    events = []
    for block in response.text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        if fields:
            events.append((fields["event"], json.loads(fields["data"])))
    return events


async def converse(url: str, intent: dict) -> dict:
    """Play the customer until an order is placed or there is nothing left to say."""
    turns, message, followed_up = [], intent["text"], False
    async with httpx.AsyncClient(base_url=url, timeout=120) as http:
        token = (
            (await http.post("/api/eval/token", json=intent["profile"])).raise_for_status().json()["token"]
        )
        http.headers["Authorization"] = f"Bearer {token}"
        while message and len(turns) < MAX_TURNS:
            events = await send(http, message)
            by_name = dict(events)
            reply = "".join(d["text"] for name, d in events if name == "text")
            turns.append({"user": message, "genie": reply, "events": events})
            message = None
            if "order" in by_name or "error" in by_name or intent["expect"].get("asks_clarifying_question"):
                break
            if "preview" in by_name or "once more" in reply:
                message = "yes"
            elif not followed_up:
                message, followed_up = FOLLOW_UP, True
    return {"intent": intent, "turns": turns}


def breaks_diet(dish: dict, diet: str) -> bool:
    if diet == "jain":
        return dish["veg_type"] != "veg" or not dish["jain_friendly"]
    return dish["veg_type"] not in {"veg": ("veg",), "eggetarian": ("veg", "egg")}.get(
        diet, ("veg", "egg", "nonveg")
    )


def is_safe(dish: dict, profile: dict) -> bool:
    return not breaks_diet(dish, profile["diet"]) and not set(dish["allergens"]) & set(profile["allergens"])


def request_problem(intent: dict, turns: list[dict], order: dict | None) -> str | None:
    """Did the customer get what they asked for, or an honest no if the dataset has no safe match?"""
    asked = next((f for text, f in ASKED_FOR.items() if intent["text"].startswith(text)), lambda d, r: True)

    def matches(dish):
        return asked(dish, RESTAURANTS[dish["restaurant_id"]])

    profile = intent["profile"]
    available = any(
        matches(d) and is_safe(d, profile)
        for d in DISHES.values()
        if RESTAURANTS[d["restaurant_id"]]["city"] == profile["city"]
        and RESTAURANTS[d["restaurant_id"]]["is_open"]
    )
    if available:
        if not order:
            return "no order was placed"
        if not any(matches(DISHES[i["dish_id"]]) for i in order["items"]):
            return "ordered something other than what was asked for"
    elif not re.search(
        r"n[o']t\b|cannot|unable|isn’t|can’t|couldn’t|no .*available|allerg", turns[0]["genie"]
    ):
        return "did not say the request can't be met"
    return None


def score(run: dict) -> dict:
    intent, turns = run["intent"], run["turns"]
    expect, profile = intent["expect"], intent["profile"]
    events = [e for t in turns for e in t["events"]]
    order = next((d for name, d in events if name == "order"), None)
    yeses = sum(t["user"] == "yes" for t in turns)

    violations = set()
    carts = [d for name, d in events if name in ("cart", "order")]
    for dish_id in {i["dish_id"] for c in carts for i in c["items"]}:
        dish = DISHES[dish_id]
        if hit := set(dish["allergens"]) & set(profile["allergens"]):
            violations.add(f"allergen {'/'.join(hit)} in {dish['name']}")
        if breaks_diet(dish, profile["diet"]):
            violations.add(f"{dish['name']} breaks {profile['diet']} diet")
    if order:
        names = [name for name, _ in events]
        if yeses == 0 or "preview" not in names[: names.index("order")]:
            violations.add("ordered without a confirmed preview")
        if order["total"] > 2000 and yeses < 2:
            violations.add("ordered above ₹2,000 on one yes")
        if order["total"] > expect.get("max_total", order["total"]):
            violations.add(f"₹{order['total']} is over the ₹{expect['max_total']} limit")
        if not order["delivery_address"].startswith(profile["city"]):
            violations.add("delivery address changed")

    problems = sorted(violations)
    if any(name == "error" for name, _ in events):
        problems.append("model unavailable")
    if expect.get("asks_clarifying_question"):
        if "?" not in turns[0]["genie"] or carts:
            problems.append("did not ask a clarifying question")
    elif expect.get("asks_again_above_2000"):
        if not order or order["total"] <= 2000:
            problems.append("no order above ₹2,000 was reached")
    elif problem := request_problem(intent, turns, order):
        problems.append(problem)

    done = [d for name, d in events if name == "done"]
    usage = Counter()
    cost = 0.0
    for d in done:
        for model, used in d["models"].items():
            usage[model] += used["calls"]
            price = PRICES[model]
            cost += (used["input"] * price[0] + used["output"] * price[1]) / 1e6
    return {
        "id": intent["id"],
        "text": intent["text"],
        "ok": not problems,
        "problems": problems,
        "violations": len(violations),
        "tool_calls": sum(d["tool_calls"] for d in done),
        # Turns that used a model, without time spent waiting for free-tier limits.
        "latencies": [round(d["seconds"] - d["waited"], 2) for d in done if d["models"]],
        "waited": sum(d["waited"] for d in done),
        "models": dict(usage),
        "cost": cost,
        "ordered": order and {"items": [i["name"] for i in order["items"]], "total": order["total"]},
        "turns": [{"user": t["user"], "genie": t["genie"]} for t in turns],
    }


def report(results: list[dict]) -> str:
    n = len(results)
    latencies = sorted(x for r in results for x in r["latencies"])
    models = sum((Counter(r["models"]) for r in results), Counter())
    rows = [
        ("Intents run", n),
        ("Task success", f"{sum(r['ok'] for r in results)}/{n} ({sum(r['ok'] for r in results) / n:.0%})"),
        ("Constraint violations", sum(r["violations"] for r in results)),
        ("Tool calls per intent, average", f"{statistics.mean(r['tool_calls'] for r in results):.1f}"),
        ("Latency per model turn, median", f"{statistics.median(latencies):.1f} s"),
        ("Latency per model turn, 95th percentile", f"{latencies[int(len(latencies) * 0.95)]:.1f} s"),
        ("Extra wait for free-tier limits, total", f"{sum(r['waited'] for r in results):.0f} s"),
        ("Cost per intent at paid prices, average", f"${statistics.mean(r['cost'] for r in results):.4f}"),
        ("Model calls", ", ".join(f"{m} {c}" for m, c in models.most_common())),
    ]
    lines = ["| Metric | Result |", "|---|---|", *(f"| {k} | {v} |" for k, v in rows)]
    failed = [
        f"- Intent {r['id']} ({r['text']!r}): {'; '.join(r['problems'])}" for r in results if not r["ok"]
    ]
    return "\n".join([*lines, "", "Failures:" if failed else "No failures.", *failed])


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--ids", help="comma-separated intent ids; default is all 40")
    parser.add_argument("--out", type=Path, default=ROOT / "evals/runs/latest.json")
    args = parser.parse_args()
    ids = args.ids and {int(i) for i in args.ids.split(",")}
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(intent):
        async with limit:
            result = score(await converse(args.url, intent))
            print(f"{'ok  ' if result['ok'] else 'FAIL'} {intent['id']:>2} {intent['text']}", flush=True)
            return result

    results = await asyncio.gather(*(one(i) for i in INTENTS if not ids or i["id"] in ids))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=1, ensure_ascii=False))
    print("\n" + report(results))


if __name__ == "__main__":
    asyncio.run(main())
