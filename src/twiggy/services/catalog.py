"""Restaurant search and menus, personalised to the calling user's profile."""

import statistics
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from twiggy.config import get_settings
from twiggy.errors import NotFound, TwiggyError
from twiggy.geo import delivery_eta, haversine_km, normalize_city, within_hours
from twiggy.guardrails import (
    Constraints,
    check_dish,
    sanitize_untrusted,
    stated_allergens,
    stated_diet,
    strictest_diet,
)
from twiggy.models import Dish, Restaurant, User
from twiggy.schemas import DishBrief, DishOut, MenuOut, RestaurantSummary, SearchOut


def open_status(r: Restaurant, now: datetime | None = None) -> tuple[bool, str | None]:
    if not r.is_open:
        return False, "Restaurant is closed today."
    if get_settings().enforce_open_hours and not within_hours(r.open_hours, now):
        return False, f"Outside opening hours ({r.open_hours} IST)."
    return True, None


def distance_km(r: Restaurant, user: User) -> float:
    return round(haversine_km(user.lat, user.lng, r.lat, r.lng), 2)


def user_constraints(user: User, extra_diet: str | None = None, extra_allergens: list[str] | None = None):
    return Constraints.build(user.diet, user.allergens, extra_diet, extra_allergens)


def dish_out(d: Dish, dist: float, c: Constraints) -> DishOut:
    violations = check_dish(d, c)
    return DishOut(
        id=d.id,
        restaurant_id=d.restaurant_id,
        name=d.name,
        veg_type=d.veg_type,
        jain_friendly=d.jain_friendly,
        spice_level=d.spice_level,
        allergens=list(d.allergens or []),
        price=d.price,
        prep_minutes=d.prep_minutes,
        rating=d.rating,
        eta_minutes=delivery_eta(d.prep_minutes, dist),
        safe_for_you=not violations,
        blocked_reasons=[v.message for v in violations],
    )


def _summary(r: Restaurant, user: User, matching: list[DishOut], dist: float) -> RestaurantSummary:
    is_open, reason = open_status(r)
    desc, flagged = sanitize_untrusted(r.description)
    median_prep = round(statistics.median(d.prep_minutes for d in r.dishes)) if r.dishes else 20
    fastest = min((d.eta_minutes for d in matching), default=delivery_eta(median_prep, dist))
    return RestaurantSummary(
        id=r.id,
        name=r.name,
        city=r.city,
        cuisine=r.cuisine,
        rating=r.rating,
        price_band=r.price_band,
        is_open_now=is_open,
        closed_reason=reason,
        distance_km=dist,
        eta_minutes=delivery_eta(median_prep, dist),
        fastest_eta_minutes=fastest,
        description=desc,
        description_flagged=flagged,
        matching_dishes=len(matching),
        cheapest_matching_price=min((d.price for d in matching), default=None),
    )


@dataclass
class SearchFilters:
    query: str | None = None
    cuisine: str | None = None
    city: str | None = None
    veg_only: bool = False
    diet: str | None = None
    avoid_allergens: list[str] | None = None
    max_price: int | None = None
    min_rating: float | None = None
    max_eta_minutes: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    include_closed: bool = False
    sort: str = "relevance"  # relevance | rating | eta | price
    limit: int = 10

    def applied(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, False, [], "relevance")}


# Words that describe a meal but appear in no dish name. Diet and allergen words become filters instead.
_NOT_DISH_WORDS = {
    *(
        "a",
        "an",
        "the",
        "some",
        "me",
        "with",
        "and",
        "no",
        "without",
        "free",
        "food",
        "dish",
        "dishes",
        "meal",
    ),
    *("lunch", "dinner", "breakfast", "snack", "light", "spicy", "jain", "vegetarian"),
    *("gluten", "dairy", "soy", "nut", "nuts", "peanut", "peanuts", "shellfish"),
}


def _text_match(needle: str, *hay: str) -> bool:
    """True if every meaningful word is present. "jain food" has none, so it matches everything."""
    words = [
        w for w in needle.lower().replace(",", " ").replace("-", " ").split() if w not in _NOT_DISH_WORDS
    ]
    blob = " ".join(hay).lower()
    return needle.lower().strip() in blob or all(w in blob for w in words)


def search_restaurants(session: Session, user: User, f: SearchFilters) -> SearchOut:
    city = normalize_city(f.city) if f.city else user.city
    if city is None:
        raise TwiggyError("UNKNOWN_CITY", f"Twiggy does not deliver in {f.city}.")
    said = f.query or ""
    diet = strictest_diet("veg" if f.veg_only else f.diet, stated_diet(said))
    c = user_constraints(user, diet, (f.avoid_allergens or []) + stated_allergens(said))
    rows = session.scalars(
        select(Restaurant).where(Restaurant.city == city).options(selectinload(Restaurant.dishes))
    ).all()

    results: list[RestaurantSummary] = []
    for r in rows:
        if f.cuisine and f.cuisine.lower() not in r.cuisine.lower():
            continue
        if f.min_rating is not None and r.rating < f.min_rating:
            continue
        is_open, _ = open_status(r)
        if not is_open and not f.include_closed:
            continue
        restaurant_hit = f.query is None or _text_match(f.query, r.name, r.cuisine)
        dist = distance_km(r, user)
        matching: list[DishOut] = []
        for d in r.dishes:
            if not restaurant_hit and not _text_match(f.query or "", d.name):
                continue
            if f.max_price is not None and d.price > f.max_price:
                continue
            if f.min_spice is not None and d.spice_level < f.min_spice:
                continue
            if f.max_spice is not None and d.spice_level > f.max_spice:
                continue
            do = dish_out(d, dist, c)
            if not do.safe_for_you:
                continue
            if f.max_eta_minutes is not None and do.eta_minutes > f.max_eta_minutes:
                continue
            matching.append(do)
        if not matching:
            continue
        matching.sort(key=lambda d: (-d.rating, d.eta_minutes))
        summary = _summary(r, user, matching, dist)
        summary.top_matches = [
            DishBrief(**d.model_dump(include=set(DishBrief.model_fields))) for d in matching[:3]
        ]
        results.append(summary)

    key = {
        "rating": lambda x: (-x.rating, x.fastest_eta_minutes),
        "eta": lambda x: (x.fastest_eta_minutes, -x.rating),
        "price": lambda x: (x.cheapest_matching_price or 0, -x.rating),
    }.get(
        f.sort,
        lambda x: (
            not x.is_open_now,
            -(x.rating * 2 + min(x.matching_dishes, 10) / 5),
            x.fastest_eta_minutes,
        ),
    )
    results.sort(key=key)
    results = results[: max(1, min(f.limit, 25))]
    return SearchOut(
        city=city,
        count=len(results),
        restaurants=results,
        applied_filters={**f.applied(), "diet": c.diet, "avoid_allergens": c.allergens},
    )


def get_restaurant(session: Session, restaurant_id: str) -> Restaurant:
    r = session.scalar(
        select(Restaurant)
        .where(Restaurant.id == restaurant_id.strip().upper())
        .options(selectinload(Restaurant.dishes))
    )
    if r is None:
        raise NotFound("RESTAURANT_NOT_FOUND", f"No restaurant with id {restaurant_id}.")
    return r


def get_menu(
    session: Session,
    user: User,
    restaurant_id: str,
    include_unsafe: bool = False,
    extra_diet: str | None = None,
    extra_allergens: list[str] | None = None,
) -> MenuOut:
    r = get_restaurant(session, restaurant_id)
    c = user_constraints(user, extra_diet, extra_allergens)
    dist = distance_km(r, user)
    all_dishes = [dish_out(d, dist, c) for d in r.dishes]
    safe = [d for d in all_dishes if d.safe_for_you]
    shown = all_dishes if include_unsafe else safe
    return MenuOut(
        restaurant=_summary(r, user, safe, dist),
        dishes=shown,
        hidden_unsafe_count=0 if include_unsafe else len(all_dishes) - len(safe),
    )
