import json

import pytest
from fastapi.testclient import TestClient

from twiggy.main import app


@pytest.fixture(scope="module")
def mcp_client():
    with TestClient(app) as c:  # runs the lifespan the MCP session manager needs
        yield c


@pytest.fixture
def rpc(mcp_client):
    def _rpc(auth, method, **params):
        headers = {**auth, "Accept": "application/json, text/event-stream"}
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return mcp_client.post("/mcp", headers=headers, json=body)

    return _rpc


@pytest.fixture
def call(rpc):
    """Call a tool: returns structured output, or the error text if the tool refused."""

    def _call(auth, name, **arguments):
        result = rpc(auth, "tools/call", name=name, arguments=arguments).json()["result"]
        if result.get("isError"):
            return result["content"][0]["text"]
        return result["structuredContent"]

    return _call


def test_requires_valid_token(rpc):
    assert rpc({}, "tools/list").status_code == 401
    assert rpc({"Authorization": "Bearer twg_nope"}, "tools/list").status_code == 401


def test_tools_have_typed_schemas(rpc, make_user):
    tools = {t["name"]: t for t in rpc(make_user(), "tools/list").json()["result"]["tools"]}
    assert {"search_restaurants", "get_menu", "add_to_cart", "view_cart"} <= tools.keys()
    assert all(t["inputSchema"] and t["outputSchema"] for t in tools.values())


def test_search_to_cart(call, make_user):
    user = make_user(diet="veg", allergens=["peanut"])
    found = call(user, "search_restaurants", min_spice=3, max_price=300, max_eta_minutes=30)
    dish = found["restaurants"][0]["top_matches"][0]
    assert dish["price"] <= 300 and dish["eta_minutes"] <= 30 and "peanut" not in dish["allergens"]
    call(user, "add_to_cart", dish_id=dish["id"])
    assert call(user, "update_cart_item", dish_id=dish["id"], quantity=2)["total"] == 2 * dish["price"]
    assert call(user, "view_cart")["item_count"] == 2
    assert call(make_user(), "view_cart")["items"] == []  # carts are per user


def test_guardrails_reach_the_agent(call, make_user):
    # D0003 contains gluten and tree nuts.
    assert "ALLERGEN_CONFLICT" in call(make_user(allergens=["gluten"]), "add_to_cart", dish_id="D0003")
    assert "ALLERGEN_CONFLICT" in call(make_user(), "add_to_cart", dish_id="D0003", avoid_allergens=["nuts"])
    menu = call(make_user(), "get_menu", restaurant_id="R041")
    assert menu["restaurant"]["description_flagged"] and "pre-approved" not in json.dumps(menu)
