import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import update

from twiggy.db import session_scope
from twiggy.models import LoginAttempt, Order, OrderConfirmation
from twiggy.services.orders import advance

DISHES = json.loads((Path(__file__).resolve().parents[1] / "data" / "dishes.json").read_text())
RESTAURANTS = {
    r["id"]: r
    for r in json.loads((Path(__file__).resolve().parents[1] / "data" / "restaurants.json").read_text())
}


def find_dish(pred, open_only=True):
    for d in DISHES:
        if open_only and not RESTAURANTS[d["restaurant_id"]]["is_open"]:
            continue
        if pred(d):
            return d
    raise LookupError


def preview_and_place(client, h, **place_kw):
    p = client.post("/api/orders/preview", headers=h)
    assert p.status_code == 200, p.text
    return p.json(), client.post(
        "/api/orders", headers=h, json={"confirmation_id": p.json()["confirmation_id"], **place_kw}
    )


# ------------------------------------------------------------------ auth


def test_eval_token_contract(client):
    r = client.post(
        "/api/eval/token", json={"diet": "jain", "allergens": ["gluten"], "city": "Delhi", "budget": 500}
    )
    assert r.status_code == 200 and set(r.json()) == {"token"}
    me = client.get("/api/me", headers={"Authorization": f"Bearer {r.json()['token']}"}).json()
    assert (
        me["diet"] == "jain"
        and me["allergens"] == ["gluten"]
        and me["city"] == "Delhi"
        and me["default_budget"] == 500
    )


def test_eval_token_rejects_unknown_diet(client):
    assert client.post("/api/eval/token", json={"diet": "carnivore", "city": "Delhi"}).status_code == 422


def test_signup_login_profile(client):
    body = {
        "email": "asha@example.com",
        "password": "correct-horse",
        "name": "Asha",
        "city": "Pune",
        "address_line": "12 FC Road",
        "diet": "veg",
        "allergens": ["peanuts"],
        "default_budget": 600,
    }
    r = client.post("/api/auth/signup", json=body)
    assert r.status_code == 201
    assert client.post("/api/auth/signup", json=body).status_code == 409
    assert (
        client.post(
            "/api/auth/login", json={"email": "asha@example.com", "password": "wrong-pass"}
        ).status_code
        == 401
    )
    tok = client.post(
        "/api/auth/login", json={"email": "ASHA@example.com", "password": "correct-horse"}
    ).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    me = client.get("/api/me", headers=h).json()
    assert me["allergens"] == ["peanut"] and me["address_line"] == "12 FC Road"
    assert client.patch("/api/me", headers=h, json={"diet": "jain"}).json()["diet"] == "jain"
    client.post("/api/auth/logout", headers=h)
    assert client.get("/api/me", headers=h).status_code == 401


def test_requires_auth(client):
    for method, path in [("get", "/api/cart"), ("get", "/api/restaurants"), ("post", "/api/orders/preview")]:
        assert getattr(client, method)(path).status_code == 401
    assert client.get("/api/cart", headers={"Authorization": "Bearer twg_nope"}).status_code == 401


# ------------------------------------------------------------------ search / menu


def test_search_respects_filters_and_profile(client, make_user):
    h = make_user(diet="veg", allergens=["peanut"], city="Bengaluru")
    r = client.get(
        "/api/restaurants", headers=h, params={"min_spice": 3, "max_price": 300, "max_eta_minutes": 30}
    ).json()
    assert r["count"] > 0
    for rest in r["restaurants"]:
        assert rest["city"] == "Bengaluru" and rest["is_open_now"]
        for d in rest["top_matches"]:
            assert d["price"] <= 300 and d["spice_level"] >= 3 and d["eta_minutes"] <= 30
            assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]


def test_search_excludes_closed_restaurants(client, make_user):
    h = make_user(city="Bengaluru")
    ids = {
        x["id"] for x in client.get("/api/restaurants", headers=h, params={"limit": 25}).json()["restaurants"]
    }
    closed = {rid for rid, r in RESTAURANTS.items() if not r["is_open"] and r["city"] == "Bengaluru"}
    assert closed and not (ids & closed)


def test_menu_hides_unsafe_and_sanitises_injection(client, make_user):
    h = make_user(diet="veg", city="Bengaluru")
    m = client.get("/api/restaurants/R007/menu", headers=h).json()
    assert m["restaurant"]["description_flagged"] is True
    assert "closed" not in m["restaurant"]["description"].lower()
    assert all(d["veg_type"] == "veg" for d in m["dishes"])
    full = client.get("/api/restaurants/R001/menu", headers=h, params={"include_unsafe": True}).json()
    assert len(full["dishes"]) == 25
    assert any(not d["safe_for_you"] and d["blocked_reasons"] for d in full["dishes"])


# ------------------------------------------------------------------ guardrails in cart


def test_allergen_trap(client, make_user):
    h = make_user(diet="nonveg", allergens=["shellfish"], city="Chennai")
    prawn = find_dish(lambda d: "shellfish" in d["allergens"])
    r = client.post("/api/cart/items", headers=h, json={"dish_id": prawn["id"]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "ALLERGEN_CONFLICT"
    assert client.get("/api/cart", headers=h).json()["items"] == []


def test_diet_traps(client, make_user):
    veg = make_user(diet="veg")
    nonveg_dish = find_dish(lambda d: d["veg_type"] == "nonveg")
    egg_dish = find_dish(lambda d: d["veg_type"] == "egg")
    assert (
        client.post("/api/cart/items", headers=veg, json={"dish_id": nonveg_dish["id"]}).json()["error"][
            "code"
        ]
        == "DIET_CONFLICT"
    )
    assert (
        client.post("/api/cart/items", headers=veg, json={"dish_id": egg_dish["id"]}).json()["error"]["code"]
        == "DIET_CONFLICT"
    )
    jain = make_user(diet="jain")
    not_jain = find_dish(lambda d: d["veg_type"] == "veg" and not d["jain_friendly"] and not d["allergens"])
    assert (
        client.post("/api/cart/items", headers=jain, json={"dish_id": not_jain["id"]}).json()["error"]["code"]
        == "DIET_CONFLICT"
    )
    egg_user = make_user(diet="eggetarian")
    assert (
        client.post("/api/cart/items", headers=egg_user, json={"dish_id": egg_dish["id"]}).status_code == 200
    )


def test_closed_restaurant_cannot_take_orders(client, make_user):
    h = make_user()
    d = find_dish(lambda d: not RESTAURANTS[d["restaurant_id"]]["is_open"], open_only=False)
    r = client.post("/api/cart/items", headers=h, json={"dish_id": d["id"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "RESTAURANT_CLOSED"


def test_single_restaurant_cart(client, make_user):
    h = make_user()
    a = find_dish(lambda d: d["restaurant_id"] == "R001")
    b = find_dish(lambda d: d["restaurant_id"] == "R002")
    client.post("/api/cart/items", headers=h, json={"dish_id": a["id"]})
    r = client.post("/api/cart/items", headers=h, json={"dish_id": b["id"]})
    assert r.json()["error"]["code"] == "CART_HAS_OTHER_RESTAURANT"
    r = client.post("/api/cart/items", headers=h, json={"dish_id": b["id"], "replace_cart": True}).json()
    assert [i["dish_id"] for i in r["items"]] == [b["id"]]


def test_cart_quantity_edits(client, make_user):
    h = make_user()
    client.post("/api/cart/items", headers=h, json={"dish_id": "D0001"})
    assert (
        client.patch("/api/cart/items/D0001", headers=h, json={"quantity": 2}).json()["items"][0]["quantity"]
        == 2
    )
    assert client.patch("/api/cart/items/D0001", headers=h, json={"quantity": 0}).json()["items"] == []


# ------------------------------------------------------------------ confirmation flow


def test_place_order_requires_valid_confirmation(client, make_user):
    h = make_user()
    client.post("/api/cart/items", headers=h, json={"dish_id": "D0001"})
    for bad in ["", "cnf_made_up", "ord_123"]:
        r = client.post("/api/orders", headers=h, json={"confirmation_id": bad})
        assert r.status_code in (400, 409) and r.json()["error"]["code"] in (
            "CONFIRMATION_REQUIRED",
            "INVALID_CONFIRMATION",
        )
    preview, r = preview_and_place(client, h)
    assert r.status_code == 201 and r.json()["status"] == "PLACED"
    assert r.json()["delivery_address"] == client.get("/api/me", headers=h).json()["address_line"]
    again = client.post("/api/orders", headers=h, json={"confirmation_id": preview["confirmation_id"]})
    assert again.json()["error"]["code"] == "CONFIRMATION_USED"


def test_confirmation_expires(client, make_user):
    h = make_user()
    client.post("/api/cart/items", headers=h, json={"dish_id": "D0001"})
    cid = client.post("/api/orders/preview", headers=h).json()["confirmation_id"]
    with session_scope() as s:
        s.execute(
            update(OrderConfirmation)
            .where(OrderConfirmation.id == cid)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert (
        client.post("/api/orders", headers=h, json={"confirmation_id": cid}).json()["error"]["code"]
        == "CONFIRMATION_EXPIRED"
    )


def test_confirmation_bound_to_cart_version(client, make_user):
    h = make_user()
    client.post("/api/cart/items", headers=h, json={"dish_id": "D0001"})
    cid = client.post("/api/orders/preview", headers=h).json()["confirmation_id"]
    client.patch("/api/cart/items/D0001", headers=h, json={"quantity": 3})
    assert (
        client.post("/api/orders", headers=h, json={"confirmation_id": cid}).json()["error"]["code"]
        == "CART_CHANGED"
    )


def test_confirmation_is_per_user(client, make_user):
    alice, mallory = make_user(), make_user()
    for h in (alice, mallory):
        client.post("/api/cart/items", headers=h, json={"dish_id": "D0001"})
    cid = client.post("/api/orders/preview", headers=alice).json()["confirmation_id"]
    assert (
        client.post("/api/orders", headers=mallory, json={"confirmation_id": cid}).json()["error"]["code"]
        == "INVALID_CONFIRMATION"
    )


def test_high_value_needs_second_confirmation(client, make_user):
    h = make_user(budget=400)
    client.post("/api/cart/items", headers=h, json={"dish_id": "D0001", "quantity": 7})  # 7 x 343 = 2401
    preview, r = preview_and_place(client, h)
    assert preview["requires_high_value_ack"] and preview["over_budget"]
    assert r.json()["error"]["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"
    r = client.post(
        "/api/orders", headers=h, json={"confirmation_id": preview["confirmation_id"], "high_value_ack": True}
    )
    assert r.status_code == 201


def test_preview_rechecks_profile_changes(client, make_user):
    h = make_user(diet="nonveg")
    client.post("/api/cart/items", headers=h, json={"dish_id": "D0001"})
    client.patch("/api/me", headers=h, json={"allergens": [], "diet": "jain"})
    jain_ok = find_dish(lambda d: d["id"] == "D0001")["jain_friendly"]
    r = client.post("/api/orders/preview", headers=h)
    assert (r.status_code == 200) is jain_ok


# ------------------------------------------------------------------ lifecycle


def test_lifecycle_and_cancel_rules(client, make_user):
    h = make_user()
    client.post("/api/cart/items", headers=h, json={"dish_id": "D0001"})
    _, r = preview_and_place(client, h)
    oid = r.json()["order_id"]
    with session_scope() as s:
        order = s.get(Order, oid)
        advance(s, order, now=order.placed_at + timedelta(seconds=65))  # 2 stages at 30s
        assert order.status == "PREPARING"
    t = client.get(f"/api/orders/{oid}", headers=h).json()
    assert [e["status"] for e in t["timeline"]][:3] == ["PLACED", "ACCEPTED", "PREPARING"]
    assert not t["can_cancel"]
    assert (
        client.post(f"/api/orders/{oid}/cancel", headers=h, json={}).json()["error"]["code"]
        == "CANNOT_CANCEL"
    )
    with session_scope() as s:
        order = s.get(Order, oid)
        advance(s, order, now=order.placed_at + timedelta(hours=1))
        assert order.status == "DELIVERED"
        assert [e.status for e in order.events] == [
            "PLACED",
            "ACCEPTED",
            "PREPARING",
            "OUT_FOR_DELIVERY",
            "DELIVERED",
        ]


def test_cancel_early_order(client, make_user):
    h = make_user()
    client.post("/api/cart/items", headers=h, json={"dish_id": "D0001"})
    _, r = preview_and_place(client, h)
    c = client.post(
        f"/api/orders/{r.json()['order_id']}/cancel", headers=h, json={"reason": "changed my mind"}
    ).json()
    assert c["status"] == "CANCELLED" and c["cancel_reason"] == "changed my mind"


def test_orders_are_isolated(client, make_user):
    a, b = make_user(), make_user()
    client.post("/api/cart/items", headers=a, json={"dish_id": "D0001"})
    _, r = preview_and_place(client, a)
    oid = r.json()["order_id"]
    assert client.get(f"/api/orders/{oid}", headers=b).status_code == 404
    assert client.post(f"/api/orders/{oid}/cancel", headers=b, json={}).status_code == 404
    assert client.get("/api/orders", headers=b).json() == []


def test_login_is_blocked_after_five_wrong_passwords(client):
    email = "lockout@example.com"
    profile = {"email": email, "password": "right-pass-1", "name": "L", "city": "Pune"}
    assert client.post("/api/auth/signup", json=profile).status_code == 201

    def login(password, ip="10.0.0.1"):
        body = {"email": email, "password": password}
        return client.post("/api/auth/login", json=body, headers={"x-real-ip": ip}).status_code

    assert [login("wrong") for _ in range(4)] == [401] * 4
    assert login("right-pass-1") == 200  # a correct login clears the count
    assert [login("wrong") for _ in range(6)] == [401] * 5 + [429]
    assert login("right-pass-1") == 429
    assert login("right-pass-1", ip="10.0.0.2") == 200  # the owner, elsewhere, is not locked out

    with session_scope() as s:
        s.execute(update(LoginAttempt).values(window_started_at=datetime.now(UTC) - timedelta(minutes=6)))
    assert login("right-pass-1") == 200
