from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from twiggy.api.deps import SESSION_COOKIE, current_user, token_from_request
from twiggy.config import get_settings
from twiggy.db import get_session
from twiggy.models import User
from twiggy.schemas import (
    CartOut,
    Diet,
    EvalProfileIn,
    LoginIn,
    MenuOut,
    OrderOut,
    PreviewOut,
    ProfileOut,
    ProfileUpdate,
    SearchOut,
    SignupIn,
    TokenOut,
)
from twiggy.security import revoke_token
from twiggy.services import cart as cart_svc
from twiggy.services import catalog, orders, users

router = APIRouter(prefix="/api")
# scope="function": commit before the response is sent (a returned token is always usable).
DB = Annotated[Session, Depends(get_session, scope="function")]
Me = Annotated[User, Depends(current_user)]


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=True,
        samesite="lax",
        max_age=get_settings().session_ttl_days * 86400,
    )


# ------------------------------------------------------------------ auth


@router.post("/auth/signup", response_model=TokenOut, status_code=201, tags=["auth"])
def signup(body: SignupIn, response: Response, session: DB):
    _, token = users.signup(session, body)
    _set_cookie(response, token)
    return TokenOut(token=token)


@router.post("/auth/login", response_model=TokenOut, tags=["auth"])
def login(body: LoginIn, request: Request, response: Response, session: DB):
    # Vercel sets x-real-ip itself, so a client can't fake it there.
    ip = request.headers.get("x-real-ip") or request.client.host
    _, token = users.login(session, body, ip)
    _set_cookie(response, token)
    return TokenOut(token=token)


@router.post("/auth/logout", status_code=204, tags=["auth"])
def logout(request: Request, response: Response, session: DB):
    token = token_from_request(request)
    if token:
        revoke_token(session, token)
    response.delete_cookie(SESSION_COOKIE)


@router.post("/eval/token", response_model=TokenOut, tags=["eval"])
def eval_token(body: EvalProfileIn, session: DB):
    """Create a fresh user with this profile; the token works as the MCP bearer token."""
    _, token = users.create_eval_user(session, body)
    return TokenOut(token=token)


# ------------------------------------------------------------------ profile


@router.get("/me", response_model=ProfileOut, tags=["profile"])
def me(user: Me):
    return user


@router.patch("/me", response_model=ProfileOut, tags=["profile"])
def update_me(body: ProfileUpdate, user: Me, session: DB):
    return users.update_profile(session, user, body)


class ApiTokenIn(BaseModel):
    label: str = Field(default="mcp", max_length=80)


@router.post("/me/tokens", response_model=TokenOut, tags=["profile"])
def create_token(body: ApiTokenIn, user: Me, session: DB):
    """Personal bearer token for connecting an MCP client (Claude Desktop, Cursor, Inspector)."""
    return TokenOut(token=users.create_api_token(session, user, body.label))


# ------------------------------------------------------------------ catalogue


@router.get("/restaurants", response_model=SearchOut, tags=["catalogue"])
def search(
    user: Me,
    session: DB,
    q: str | None = None,
    cuisine: str | None = None,
    city: str | None = None,
    veg_only: bool = False,
    diet: Diet | None = None,
    avoid_allergens: Annotated[list[str] | None, Query()] = None,
    max_price: int | None = Query(default=None, gt=0),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_eta_minutes: int | None = Query(default=None, gt=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    include_closed: bool = False,
    sort: str = "relevance",
    limit: int = Query(default=10, ge=1, le=25),
):
    return catalog.search_restaurants(
        session,
        user,
        catalog.SearchFilters(
            query=q,
            cuisine=cuisine,
            city=city,
            veg_only=veg_only,
            diet=diet,
            avoid_allergens=avoid_allergens,
            max_price=max_price,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            min_spice=min_spice,
            max_spice=max_spice,
            include_closed=include_closed,
            sort=sort,
            limit=limit,
        ),
    )


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuOut, tags=["catalogue"])
def menu(restaurant_id: str, user: Me, session: DB, include_unsafe: bool = False):
    return catalog.get_menu(session, user, restaurant_id, include_unsafe=include_unsafe)


# ------------------------------------------------------------------ cart


class AddItemIn(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=50)
    replace_cart: bool = False


class UpdateItemIn(BaseModel):
    quantity: int = Field(ge=0, le=50)


@router.get("/cart", response_model=CartOut, tags=["cart"])
def view_cart(user: Me, session: DB):
    return cart_svc.cart_out(session, user)


@router.post("/cart/items", response_model=CartOut, tags=["cart"])
def add_item(body: AddItemIn, user: Me, session: DB):
    return cart_svc.add_to_cart(session, user, body.dish_id, body.quantity, body.replace_cart)


@router.patch("/cart/items/{dish_id}", response_model=CartOut, tags=["cart"])
def update_item(dish_id: str, body: UpdateItemIn, user: Me, session: DB):
    return cart_svc.update_item(session, user, dish_id, body.quantity)


@router.delete("/cart", response_model=CartOut, tags=["cart"])
def clear(user: Me, session: DB):
    return cart_svc.clear_cart(session, user)


# ------------------------------------------------------------------ orders


class PlaceOrderIn(BaseModel):
    confirmation_id: str
    high_value_ack: bool = False


class CancelIn(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


@router.post("/orders/preview", response_model=PreviewOut, tags=["orders"])
def preview(user: Me, session: DB):
    return orders.preview_order(session, user)


@router.post("/orders", response_model=OrderOut, status_code=201, tags=["orders"])
def place(body: PlaceOrderIn, user: Me, session: DB):
    return orders.place_order(session, user, body.confirmation_id, body.high_value_ack)


@router.get("/orders", response_model=list[OrderOut], tags=["orders"])
def list_orders(user: Me, session: DB):
    return orders.list_orders(session, user)


@router.get("/orders/{order_id}", response_model=OrderOut, tags=["orders"])
def track(order_id: str, user: Me, session: DB):
    return orders.track_order(session, user, order_id)


@router.post("/orders/{order_id}/cancel", response_model=OrderOut, tags=["orders"])
def cancel(order_id: str, body: CancelIn, user: Me, session: DB):
    return orders.cancel_order(session, user, order_id, body.reason)
