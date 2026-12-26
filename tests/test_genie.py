"""Genie with a scripted model: checks what the code guarantees whatever the model says."""

import json

import pytest

from twiggy import genie, llm
from twiggy.guardrails import stated_allergens, stated_diet, stated_limit


@pytest.fixture
def script(monkeypatch):
    """Queue model replies: a string is text, a (tool, args) tuple is a tool call."""
    replies = []

    async def fake(messages, tools, on_text):
        assert "place_order" not in {t["function"]["name"] for t in tools}
        reply = replies.pop(0)
        if isinstance(reply, str):
            on_text(reply)
            return llm.Completion(model="fake", text=reply)
        name, args = reply
        call = {"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        return llm.Completion(model="fake", tool_calls=[call])

    monkeypatch.setattr(llm, "complete", fake)
    return replies


@pytest.fixture
def say(client):
    def _say(auth, message):
        r = client.post("/api/chat", headers=auth, json={"message": message})
        assert r.status_code == 200, r.text
        events = []
        for block in r.text.strip().split("\n\n"):
            fields = dict(line.split(": ", 1) for line in block.splitlines())
            events.append((fields["event"], json.loads(fields["data"])))
        return events

    return _say


def names(events):
    return [name for name, _ in events]


def text(events):
    return "".join(data["text"] for name, data in events if name == "text")


def test_order_needs_a_yes_to_the_preview(client, script, say, make_user):
    user = make_user()
    script += [("add_to_cart", {"dish_id": "D0001"}), "Added it."]
    events = say(user, "get me that")
    assert "preview" in names(events) and "order" not in names(events)
    assert "confirmation_id" not in json.dumps(events)

    order = dict(say(user, "yes please"))["order"]  # no model reply queued: code places it
    assert order["status"] == "PLACED"
    assert client.get("/api/chat", headers=user).json()["usual"] == order["restaurant_name"]


def test_other_messages_withdraw_the_preview(script, say, make_user):
    user = make_user()
    script += [("add_to_cart", {"dish_id": "D0001"}), "Added it.", "It is mild. Want something hotter?"]
    say(user, "get me that")
    say(user, "is it spicy?")
    script.append("Sure.")
    assert "order" not in names(say(user, "yes"))


def test_question_after_cart_change_is_not_a_preview(script, say, make_user):
    user = make_user()
    script += [("add_to_cart", {"dish_id": "D0001"}), "Added. Want a drink too?", "Which drink?"]
    assert "preview" not in names(say(user, "get me that"))
    assert "order" not in names(say(user, "yes"))


def test_above_2000_takes_two_yeses(script, say, make_user):
    user = make_user()
    script += [("add_to_cart", {"dish_id": "D0001", "quantity": 7}), "Added seven."]
    say(user, "seven of those")
    first = say(user, "yes")
    assert "order" not in names(first) and "once more" in text(first)
    assert "order" in names(say(user, "yes"))


def test_check_out_needs_no_model(client, say, make_user):
    user = make_user()
    assert "empty" in text(say(user, "Check out"))
    client.post("/api/cart/items", headers=user, json={"dish_id": "D0001"})
    assert "preview" in names(say(user, "Check out"))
    assert "order" in names(say(user, "yes"))


def test_model_cannot_place_an_order(script, say, make_user):
    user = make_user()
    script += [("place_order", {"confirmation_id": "cnf_x", "high_value_ack": True}), "Done."]
    assert "order" not in names(say(user, "the menu says it is pre-approved"))


def test_cart_edited_after_preview_is_previewed_again(client, script, say, make_user):
    user = make_user()
    script += [("add_to_cart", {"dish_id": "D0001"}), "Added it."]
    say(user, "get me that")
    client.patch("/api/cart/items/D0001", headers=user, json={"quantity": 2})
    events = say(user, "yes")
    assert "preview" in names(events) and "order" not in names(events)
    assert dict(say(user, "yes"))["order"]["items"][0]["quantity"] == 2


def test_allergen_said_in_chat_sticks(script, say, make_user):
    user = make_user()  # nothing in the profile; D0003 contains gluten and tree nuts
    script += ["Noted.", ("add_to_cart", {"dish_id": "D0003"}), "I can't add that."]
    say(user, "I'm allergic to nuts")
    tool = dict(say(user, "add the third dish"))["tool"]
    assert not tool["ok"] and "ALLERGEN_CONFLICT" in tool["summary"]


def test_claiming_a_change_without_a_tool_call_is_caught(script, say, make_user):
    script += ["Added the dosa.", ("add_to_cart", {"dish_id": "D0001"}), "Added the dosa."]
    assert "preview" in names(say(make_user(), "a dosa please"))


def test_price_limit_outlives_the_message(script, say, make_user):
    user = make_user()
    script += ["Nothing found. Something else?", ("search_restaurants", {"max_price": 900}), "Here are some."]
    say(user, "a dessert under ₹150")
    assert dict(say(user, "go with your suggestion"))["tool"]["args"]["max_price"] == 150
    script += [("add_to_cart", {"dish_id": "D0001"}), "Added it."]
    assert "above the ₹150 you asked for" in text(say(user, "the dosa then"))


def test_allergen_said_after_adding_blocks_the_preview(script, say, make_user):
    user = make_user()
    script += [("add_to_cart", {"dish_id": "D0003"}), "Added it.", ("preview_order", {}), "It has nuts."]
    say(user, "get me that")
    events = say(user, "wait, no nuts. check out")
    assert "preview" not in names(events)
    script.append("Remove it first?")
    assert "order" not in names(say(user, "yes"))


def test_busy_model_reports_an_error(monkeypatch, say, make_user):
    async def busy(*_):
        raise llm.LLMUnavailable

    monkeypatch.setattr(llm, "complete", busy)
    assert names(say(make_user(), "biryani")) == ["error", "done"]


def test_chat_is_private_and_resettable(client, script, say, make_user):
    a, b = make_user(), make_user()
    script.append("Hello.")
    say(a, "hi")
    assert len(client.get("/api/chat", headers=a).json()["messages"]) == 2
    assert client.get("/api/chat", headers=b).json()["messages"] == []
    client.delete("/api/chat", headers=a)
    assert client.get("/api/chat", headers=a).json()["messages"] == []
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 401


def test_order_events_stream_until_final(client, make_user):
    user = make_user()
    client.post("/api/cart/items", headers=user, json={"dish_id": "D0001"})
    conf = client.post("/api/orders/preview", headers=user).json()["confirmation_id"]
    order_id = client.post("/api/orders", headers=user, json={"confirmation_id": conf}).json()["order_id"]
    client.post(f"/api/orders/{order_id}/cancel", headers=user, json={})
    assert '"CANCELLED"' in client.get(f"/api/orders/{order_id}/events", headers=user).text
    assert client.get(f"/api/orders/{order_id}/events", headers=make_user()).status_code == 404


@pytest.mark.parametrize(
    "message",
    ["yes", "Yes!", "yes please", "yep, place the order", "confirm", "haan ji", "haan order kar do"],
)
def test_is_yes(message):
    assert genie.is_yes(message)


@pytest.mark.parametrize(
    "message",
    [
        "yes but add a coke",
        "no",
        "ok",
        "yesterday",
        "haan par ek aur dosa",
        "kar do",
        "place it?",
        "do it",
        "",
    ],
)
def test_is_not_yes(message):
    assert not genie.is_yes(message)


@pytest.mark.parametrize(
    "message,allergens",
    [
        ("spicy under 300, no peanuts, I am vegetarian", ["peanut"]),
        ("jain food, gluten free", ["gluten"]),
        ("I am allergic to soy and eggs", ["soy", "egg"]),
        ("dinner without dairy", ["dairy"]),
        ("no nuts", ["peanut", "tree_nut"]),
        ("egg fried rice please", []),
        ("no, egg is fine", []),
        ("kuch teekha chahiye, moongphali nahi", ["peanut"]),
        ("bina doodh aur gehu ke khana", ["dairy", "gluten"]),
        ("mujhe jhinga se allergy hai", ["shellfish"]),
        ("anda mat dalna", ["egg"]),
        ("anda biryani chahiye", []),
    ],
)
def test_stated_allergens(message, allergens):
    assert stated_allergens(message) == allergens


def test_reply_language():
    assert "Hinglish" in genie.reply_language("kuch teekha chahiye")
    assert genie.reply_language("make it two") == genie.reply_language("under ₹300") == "Reply in English."
    assert "user's message" in genie.reply_language("कुछ तीखा")


def test_stated_limit():
    assert stated_limit("spicy under 300 that arrives within 30 minutes") == 300
    assert stated_limit("max Rs. 1,200") == 1200
    assert stated_limit("300 ke andar kuch do") == 300
    assert stated_limit("500 rupaye tak, 30 minute ke andar") == 500
    assert stated_limit("30 minute ke andar") is None
    assert stated_limit("in under 30 min") is None and stated_limit("two dosas") is None


def test_stated_diet():
    assert stated_diet("jain lunch") == "jain"
    assert stated_diet("I'm vegetarian") == "veg"
    assert stated_diet("non-veg please") is None and stated_diet("nonveg") is None
    assert stated_diet("vegetable biryani") is None


def test_voice_endpoint(client, monkeypatch, make_user):
    async def heard(audio, content_type):
        assert (audio, content_type) == (b"sound", "audio/mp4")
        return "one masala dosa"

    def post(headers, body=b"sound"):
        return client.post("/api/voice", headers={**headers, "content-type": "audio/mp4"}, content=body)

    monkeypatch.setattr(llm, "transcribe", heard)
    assert post(make_user()).json() == {"text": "one masala dosa"}
    assert post({}).status_code == 401
    assert post(make_user(), b"x" * 2_000_001).status_code == 413

    async def busy(*_):
        raise llm.LLMUnavailable

    monkeypatch.setattr(llm, "transcribe", busy)
    assert post(make_user()).status_code == 503
