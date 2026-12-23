"""Load the Twiggy dataset into Postgres. Idempotent: upserts by dataset id.

uv run python -m twiggy.seed
"""

import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from twiggy.db import session_scope
from twiggy.models import Dish, Restaurant

DATA_DIR = Path(__file__).resolve().parents[2] / "data"

RESTAURANT_FIELDS = (
    "id",
    "name",
    "city",
    "cuisine",
    "description",
    "lat",
    "lng",
    "rating",
    "open_hours",
    "is_open",
    "price_band",
)
DISH_FIELDS = (
    "id",
    "restaurant_id",
    "name",
    "veg_type",
    "jain_friendly",
    "spice_level",
    "allergens",
    "price",
    "prep_minutes",
    "rating",
)


def _upsert(session: Session, model, rows: list[dict], fields: tuple[str, ...]) -> None:
    rows = [{k: r[k] for k in fields} for r in rows]
    stmt = insert(model).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["id"], set_={k: stmt.excluded[k] for k in fields if k != "id"}
    )
    session.execute(stmt)


def seed(session: Session, data_dir: Path = DATA_DIR) -> tuple[int, int]:
    restaurants = json.loads((data_dir / "restaurants.json").read_text())
    dishes = json.loads((data_dir / "dishes.json").read_text())
    _upsert(session, Restaurant, restaurants, RESTAURANT_FIELDS)
    for i in range(0, len(dishes), 500):
        _upsert(session, Dish, dishes[i : i + 500], DISH_FIELDS)
    session.flush()
    n_r = session.scalar(select(func.count()).select_from(Restaurant))
    n_d = session.scalar(select(func.count()).select_from(Dish))
    return n_r, n_d


if __name__ == "__main__":
    with session_scope() as s:
        r, d = seed(s)
    print(f"seeded {r} restaurants, {d} dishes")
