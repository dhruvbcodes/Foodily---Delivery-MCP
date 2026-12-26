import httpx2
import pytest

from twiggy import moment as m


@pytest.mark.parametrize(
    "now,label,idea",
    [
        (m.Moment("Mumbai", 18, 26, raining=True), "Rainy evening in Mumbai, 26°C", "rain"),
        (m.Moment("Delhi", 8, 9), "Morning in Delhi, 9°C", "cold"),
        (m.Moment("Chennai", 13, 36), "Afternoon in Chennai, 36°C", "heat"),
        (m.Moment("Pune", 1), "Night in Pune", "Biryani for dinner"),
    ],
)
def test_label_and_ideas(now, label, idea):
    assert now.label == label
    assert any(idea in text for text in now.ideas({"Biryani", "Chinese", "Healthy", "North Indian"}))
    assert now.ideas(set()) == ["Kuch halka, 300 ke andar"]


def test_weather_failure_is_quiet_and_asked_once(monkeypatch):
    calls = []

    def down(*_, **__):
        calls.append(1)
        raise httpx2.ConnectTimeout("slow")

    monkeypatch.setattr(m, "_cache", {})
    monkeypatch.setattr(httpx2, "get", down)
    assert m.moment("Pune").temperature is None
    assert m.moment("Pune").temperature is None
    assert len(calls) == 1


def test_weather_is_read(monkeypatch):
    reply = httpx2.Response(
        200,
        json={"current": {"temperature_2m": 24.6, "weather_code": 61}},
        request=httpx2.Request("GET", "http://x"),
    )
    monkeypatch.setattr(m, "_cache", {})
    monkeypatch.setattr(httpx2, "get", lambda *_, **__: reply)
    now = m.moment("Mumbai")
    assert now.raining and now.temperature == 24.6
