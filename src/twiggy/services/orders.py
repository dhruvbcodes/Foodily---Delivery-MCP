"""Order preview/confirmation, placement, lifecycle simulator, tracking and cancellation.

Why the confirmation id lives in code: an LLM can be talked into "just placing the order"
(see the injected restaurant descriptions). place_order therefore refuses unless it gets an
unguessable id that preview_order issued to *this* user for *this exact cart version*, unused
and unexpired. Whatever the model believes, the order cannot happen without that preview step.
"""

import secrets
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from twiggy.config import get_settings
from twiggy.errors import Conflict, NotFound, TwiggyError
from twiggy.guardrails import check_dish
from twiggy.models import Cart, CartItem, Order, OrderConfirmation, OrderEvent, User
from twiggy.schemas import OrderEventOut, OrderOut, PreviewOut
from twiggy.services.cart import cart_out
from twiggy.services.catalog import get_restaurant, open_status, user_constraints

LIFECYCLE = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELLABLE = ("PLACED", "ACCEPTED")


def _now() -> datetime:
    return datetime.now(UTC)


# ----------------------------------------------------------------- preview


def preview_order(session: Session, user: User) -> PreviewOut:
    s = get_settings()
    cart = session.scalar(select(Cart).where(Cart.user_id == user.id).with_for_update())
    if cart is None or not cart.items:
        raise TwiggyError("CART_EMPTY", "Your cart is empty. Add dishes before previewing.")
    restaurant = get_restaurant(session, cart.restaurant_id)
    is_open, reason = open_status(restaurant)
    if not is_open:
        raise Conflict("RESTAURANT_CLOSED", f"{restaurant.name} can't take orders right now: {reason}")

    # Re-check every line: the profile may have changed since the dish was added.
    c = user_constraints(user)
    for item in cart.items:
        v = check_dish(item.dish, c)
        if v:
            raise TwiggyError(
                v[0].code, v[0].message + " Remove it from the cart first.", dish_id=item.dish_id
            )

    co = cart_out(session, user, cart)
    high_value = co.total > s.high_value_threshold
    conf = OrderConfirmation(
        id="cnf_" + secrets.token_urlsafe(18),
        user_id=user.id,
        restaurant_id=restaurant.id,
        cart_version=cart.version,
        lines=[line.model_dump() for line in co.items],
        subtotal=co.subtotal,
        delivery_fee=co.delivery_fee,
        total=co.total,
        eta_minutes=co.eta_minutes or 0,
        high_value=high_value,
        expires_at=_now() + timedelta(seconds=s.confirmation_ttl_seconds),
    )
    session.add(conf)
    session.flush()

    instructions = (
        "Show this preview to the user and ask them to confirm. Only after they explicitly say yes, "
        "call place_order with this confirmation_id."
    )
    if high_value:
        instructions += (
            f" The total ₹{co.total} is above ₹{s.high_value_threshold}: ask the user a second time to confirm "
            "this amount specifically, and pass high_value_ack=true only after they confirm again."
        )
    if co.over_budget:
        instructions += f" Note: this is above the user's usual budget of ₹{user.default_budget}; mention it."
    return PreviewOut(
        confirmation_id=conf.id,
        expires_at=conf.expires_at,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=co.items,
        subtotal=co.subtotal,
        delivery_fee=co.delivery_fee,
        total=co.total,
        eta_minutes=conf.eta_minutes,
        delivery_address=user.address_line,
        over_budget=co.over_budget,
        budget=user.default_budget,
        requires_high_value_ack=high_value,
        instructions=instructions,
    )


# ----------------------------------------------------------------- place


def place_order(session: Session, user: User, confirmation_id: str, high_value_ack: bool = False) -> OrderOut:
    if not confirmation_id or not confirmation_id.startswith("cnf_"):
        raise TwiggyError(
            "CONFIRMATION_REQUIRED", "place_order needs the confirmation_id returned by preview_order."
        )
    conf = session.scalar(
        select(OrderConfirmation)
        .where(OrderConfirmation.id == confirmation_id, OrderConfirmation.user_id == user.id)
        .with_for_update()
    )
    # Unknown and other users' ids get the same answer: no way to probe for valid ids.
    if conf is None:
        raise TwiggyError("INVALID_CONFIRMATION", "Unknown confirmation id. Call preview_order again.")
    if conf.used_at is not None:
        raise Conflict("CONFIRMATION_USED", "This confirmation id was already used to place an order.")
    if conf.expires_at <= _now():
        raise TwiggyError(
            "CONFIRMATION_EXPIRED", "This confirmation id has expired. Call preview_order again."
        )

    cart = session.scalar(select(Cart).where(Cart.user_id == user.id).with_for_update())
    if cart is None or cart.version != conf.cart_version:
        raise Conflict(
            "CART_CHANGED", "The cart changed after the preview. Call preview_order again and re-confirm."
        )
    if conf.high_value and not high_value_ack:
        raise TwiggyError(
            "HIGH_VALUE_CONFIRMATION_REQUIRED",
            f"Total ₹{conf.total} is above ₹{get_settings().high_value_threshold}. Ask the user to confirm this "
            "amount again, then call place_order with high_value_ack=true.",
            total=conf.total,
        )
    restaurant = get_restaurant(session, conf.restaurant_id)
    is_open, reason = open_status(restaurant)
    if not is_open:
        raise Conflict("RESTAURANT_CLOSED", f"{restaurant.name} can't take orders right now: {reason}")
    c = user_constraints(user)
    for item in cart.items:
        v = check_dish(item.dish, c)
        if v:
            raise TwiggyError(v[0].code, v[0].message, dish_id=item.dish_id)

    now = _now()
    order = Order(
        id="ord_" + secrets.token_hex(6),
        user_id=user.id,
        restaurant_id=restaurant.id,
        confirmation_id=conf.id,
        lines=conf.lines,
        subtotal=conf.subtotal,
        delivery_fee=conf.delivery_fee,
        total=conf.total,
        eta_minutes=conf.eta_minutes,
        # The address always comes from the profile; no tool input can change it.
        delivery_address=user.address_line,
        delivery_lat=user.lat,
        delivery_lng=user.lng,
        status="PLACED",
        placed_at=now,
        status_updated_at=now,
    )
    session.add(order)
    session.add(OrderEvent(order_id=order.id, status="PLACED", at=now))
    conf.used_at = now
    session.execute(delete(CartItem).where(CartItem.user_id == user.id))
    cart.restaurant_id = None
    cart.version += 1
    session.flush()
    return order_out(session, order)


# ----------------------------------------------------------------- simulator


def advance(session: Session, order: Order, now: datetime | None = None) -> Order:
    """Move the order along its lifecycle based on elapsed time.

    Status is a pure function of placed_at and the stage length, so no background worker is
    needed (works on serverless). Each stage passed is persisted once, with its scheduled time.
    """
    if order.status in ("DELIVERED", "CANCELLED"):
        return order
    now = now or _now()
    stage = get_settings().order_stage_seconds
    elapsed = (now - order.placed_at).total_seconds()
    target = min(len(LIFECYCLE) - 1, int(elapsed // stage))
    current = LIFECYCLE.index(order.status)
    for i in range(current + 1, target + 1):
        at = order.placed_at + timedelta(seconds=i * stage)
        session.add(OrderEvent(order_id=order.id, status=LIFECYCLE[i], at=at))
        order.status = LIFECYCLE[i]
        order.status_updated_at = at
    if target > current:
        session.flush()
        session.expire(order, ["events"])
    return order


def _get_order(session: Session, user: User, order_id: str | None, lock: bool = False) -> Order:
    q = select(Order).where(Order.user_id == user.id)
    q = q.where(Order.id == order_id.strip()) if order_id else q.order_by(Order.placed_at.desc()).limit(1)
    if lock:
        q = q.with_for_update(of=Order)
    order = session.scalar(q)
    if order is None:
        raise NotFound("ORDER_NOT_FOUND", "No such order." if order_id else "You have no orders yet.")
    return order


def order_out(session: Session, order: Order) -> OrderOut:
    session.refresh(order, ["events"])
    stage = get_settings().order_stage_seconds
    return OrderOut(
        order_id=order.id,
        status=order.status,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant.name,
        items=[
            {
                "dish_id": x["dish_id"],
                "name": x["name"],
                "quantity": x["quantity"],
                "line_total": x["line_total"],
            }
            for x in order.lines
        ],
        total=order.total,
        eta_minutes=order.eta_minutes,
        placed_at=order.placed_at,
        # Simulated clock: the demo lifecycle runs at ORDER_STAGE_SECONDS per stage.
        estimated_delivery_at=order.placed_at + timedelta(seconds=stage * (len(LIFECYCLE) - 1)),
        delivery_address=order.delivery_address,
        can_cancel=order.status in CANCELLABLE,
        timeline=[OrderEventOut(status=e.status, at=e.at) for e in order.events],
        cancel_reason=order.cancel_reason,
    )


def track_order(session: Session, user: User, order_id: str | None = None) -> OrderOut:
    order = _get_order(session, user, order_id, lock=True)
    advance(session, order)
    return order_out(session, order)


def cancel_order(session: Session, user: User, order_id: str, reason: str | None = None) -> OrderOut:
    order = _get_order(session, user, order_id, lock=True)
    advance(session, order)
    if order.status == "CANCELLED":
        raise Conflict("ALREADY_CANCELLED", "This order is already cancelled.")
    if order.status not in CANCELLABLE:
        raise Conflict(
            "CANNOT_CANCEL",
            f"Order is {order.status}; it can only be cancelled before the restaurant starts preparing it.",
            status=order.status,
        )
    now = _now()
    order.status = "CANCELLED"
    order.status_updated_at = now
    order.cancelled_at = now
    order.cancel_reason = (reason or "Cancelled by user")[:300]
    session.add(OrderEvent(order_id=order.id, status="CANCELLED", at=now))
    session.flush()
    return order_out(session, order)


def usual_order(session: Session, user: User) -> Order | None:
    """Latest order from the restaurant this user orders from most."""
    rows = session.scalars(
        select(Order)
        .where(Order.user_id == user.id, Order.status != "CANCELLED")
        .order_by(Order.placed_at.desc())
        .limit(20)
    ).all()
    counts = Counter(o.restaurant_id for o in rows)
    return max(rows, key=lambda o: counts[o.restaurant_id], default=None)


def list_orders(session: Session, user: User, limit: int = 10) -> list[OrderOut]:
    rows = session.scalars(
        select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit)
    ).all()
    out = []
    for o in rows:
        advance(session, o)
        out.append(order_out(session, o))
    return out
