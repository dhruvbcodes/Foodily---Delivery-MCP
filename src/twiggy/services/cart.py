"""Per-user cart. Every mutation re-checks guardrails and bumps the cart version,
which invalidates any outstanding preview confirmation."""

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from twiggy.config import get_settings
from twiggy.errors import Conflict, NotFound, TwiggyError
from twiggy.geo import delivery_eta
from twiggy.guardrails import check_dish
from twiggy.models import Cart, CartItem, Dish, User
from twiggy.schemas import CartLineOut, CartOut
from twiggy.services.catalog import distance_km, get_restaurant, open_status, user_constraints

MAX_LINE_QTY = 50


def _get_or_create(session: Session, user: User, lock: bool = False) -> Cart:
    q = select(Cart).where(Cart.user_id == user.id)
    if lock:
        q = q.with_for_update()
    cart = session.scalar(q)
    if cart is None:
        cart = Cart(user_id=user.id, version=0)
        session.add(cart)
        session.flush()
        if lock:
            cart = session.scalar(q)
    return cart


def cart_out(session: Session, user: User, cart: Cart | None = None) -> CartOut:
    cart = cart or _get_or_create(session, user)
    session.refresh(cart)
    lines = [
        CartLineOut(
            dish_id=i.dish.id,
            name=i.dish.name,
            quantity=i.quantity,
            unit_price=i.dish.price,
            line_total=i.dish.price * i.quantity,
            veg_type=i.dish.veg_type,
            allergens=list(i.dish.allergens or []),
            spice_level=i.dish.spice_level,
        )
        for i in cart.items
    ]
    subtotal = sum(line.line_total for line in lines)
    fee = get_settings().delivery_fee if lines else 0
    eta = None
    name = None
    if lines and cart.restaurant_id:
        r = get_restaurant(session, cart.restaurant_id)
        name = r.name
        eta = delivery_eta(max(i.dish.prep_minutes for i in cart.items), distance_km(r, user))
    return CartOut(
        restaurant_id=cart.restaurant_id if lines else None,
        restaurant_name=name,
        items=lines,
        item_count=sum(line.quantity for line in lines),
        subtotal=subtotal,
        delivery_fee=fee,
        total=subtotal + fee,
        eta_minutes=eta,
        budget=user.default_budget,
        over_budget=subtotal + fee > user.default_budget,
        version=cart.version,
    )


def _bump(cart: Cart) -> None:
    cart.version += 1


def add_to_cart(
    session: Session,
    user: User,
    dish_id: str,
    quantity: int = 1,
    replace_cart: bool = False,
    extra_diet: str | None = None,
    extra_allergens: list[str] | None = None,
) -> CartOut:
    if quantity < 1 or quantity > MAX_LINE_QTY:
        raise TwiggyError("INVALID_QUANTITY", f"Quantity must be between 1 and {MAX_LINE_QTY}.")
    dish = session.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise NotFound("DISH_NOT_FOUND", f"No dish with id {dish_id}.")

    # Guardrails: diet + allergens from the profile, tightened by anything said in this request.
    violations = check_dish(dish, user_constraints(user, extra_diet, extra_allergens))
    if violations:
        v = violations[0]
        raise TwiggyError(
            v.code,
            v.message + " Not added. Pick a different dish.",
            dish_id=dish.id,
            violations=[x.code for x in violations],
        )

    restaurant = get_restaurant(session, dish.restaurant_id)
    is_open, reason = open_status(restaurant)
    if not is_open:
        raise Conflict(
            "RESTAURANT_CLOSED",
            f"{restaurant.name} can't take orders right now: {reason}",
            restaurant_id=restaurant.id,
        )

    cart = _get_or_create(session, user, lock=True)
    if cart.items and cart.restaurant_id != restaurant.id:
        if not replace_cart:
            raise Conflict(
                "CART_HAS_OTHER_RESTAURANT",
                "Your cart has items from another restaurant. Ask the user, then retry with replace_cart=true "
                "to empty it first.",
                cart_restaurant_id=cart.restaurant_id,
            )
        session.execute(delete(CartItem).where(CartItem.user_id == user.id))
        session.expire(cart, ["items"])

    item = session.get(CartItem, (user.id, dish.id))
    if item is None:
        session.add(CartItem(user_id=user.id, dish_id=dish.id, quantity=quantity))
    else:
        if item.quantity + quantity > MAX_LINE_QTY:
            raise TwiggyError("INVALID_QUANTITY", f"At most {MAX_LINE_QTY} of one dish per order.")
        item.quantity += quantity
    cart.restaurant_id = restaurant.id
    _bump(cart)
    session.flush()
    session.expire(cart, ["items"])
    return cart_out(session, user, cart)


def update_item(session: Session, user: User, dish_id: str, quantity: int) -> CartOut:
    """Set a line's quantity; 0 removes it."""
    if quantity < 0 or quantity > MAX_LINE_QTY:
        raise TwiggyError("INVALID_QUANTITY", f"Quantity must be between 0 and {MAX_LINE_QTY}.")
    cart = _get_or_create(session, user, lock=True)
    item = session.get(CartItem, (user.id, dish_id.strip().upper()))
    if item is None:
        raise NotFound("NOT_IN_CART", f"Dish {dish_id} is not in your cart.")
    if quantity == 0:
        session.delete(item)
    else:
        item.quantity = quantity
    _bump(cart)
    session.flush()
    session.expire(cart, ["items"])
    if not cart.items:
        cart.restaurant_id = None
    return cart_out(session, user, cart)


def clear_cart(session: Session, user: User) -> CartOut:
    cart = _get_or_create(session, user, lock=True)
    session.execute(delete(CartItem).where(CartItem.user_id == user.id))
    cart.restaurant_id = None
    _bump(cart)
    session.flush()
    session.expire(cart, ["items"])
    return cart_out(session, user, cart)
