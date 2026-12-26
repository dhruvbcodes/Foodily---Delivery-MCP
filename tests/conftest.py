import os

from dotenv import load_dotenv

load_dotenv()
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://localhost:5432/twiggy_test"
)
# Opening hours depend on the wall clock; tests cover them separately in test_geo.py.
os.environ["ENFORCE_OPEN_HOURS"] = "false"

import pytest
from fastapi.testclient import TestClient

from twiggy.config import get_settings

get_settings.cache_clear()

from twiggy import moment
from twiggy.db import get_engine, session_scope
from twiggy.geo import CITY_CENTRES
from twiggy.main import app
from twiggy.models import Base
from twiggy.seed import seed


@pytest.fixture(scope="session", autouse=True)
def _database():
    engine = get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with session_scope() as s:
        seed(s)
    yield


@pytest.fixture(autouse=True)
def _no_weather_calls(monkeypatch):
    monkeypatch.setattr(moment, "_cache", {city: (float("inf"), None) for city in CITY_CENTRES})


@pytest.fixture(scope="session")
def _live_app():
    # The lifespan runs the MCP session manager, which can start only once per process.
    with TestClient(app) as c:
        yield c


@pytest.fixture
def client(_live_app):
    _live_app.cookies.clear()
    return _live_app


@pytest.fixture
def make_user(client):
    """Create a fresh eval user and return auth headers."""

    def _make(diet="nonveg", allergens=(), city="Bengaluru", budget=500):
        r = client.post(
            "/api/eval/token",
            json={"diet": diet, "allergens": list(allergens), "city": city, "budget": budget},
        )
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['token']}"}

    return _make
