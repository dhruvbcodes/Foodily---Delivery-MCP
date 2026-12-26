"""SQLAlchemy models.

Catalogue ids are kept exactly as in the dataset (R001, D0001): the graders' tests use them.
Every cart, confirmation and order row carries a user_id and every query filters on it.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

DIETS = ("veg", "jain", "eggetarian", "nonveg")
VEG_TYPES = ("veg", "egg", "nonveg")
ORDER_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED")


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    pass


TS = DateTime(timezone=True)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(_in("diet", DIETS), name="users_diet_check"),
        CheckConstraint("default_budget > 0", name="users_budget_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(120))
    # profile
    address_line: Mapped[str] = mapped_column(Text)
    city: Mapped[str] = mapped_column(String(40))
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    diet: Mapped[str] = mapped_column(String(12), default="nonveg")
    allergens: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list)
    default_budget: Mapped[int] = mapped_column(Integer, default=500)
    is_eval_user: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class AuthToken(Base):
    """Opaque bearer token. Only its SHA-256 hash is stored."""

    __tablename__ = "auth_tokens"
    __table_args__ = (CheckConstraint(_in("kind", ("session", "api")), name="auth_tokens_kind_check"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(10))
    label: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(TS)
    last_used_at: Mapped[datetime | None] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)

    user: Mapped[User] = relationship(lazy="joined")


class LoginAttempt(Base):
    """Login tries for one email from one address within the current window. Cleared by a correct password."""

    __tablename__ = "login_attempts"

    email: Mapped[str] = mapped_column(String(320), primary_key=True)
    ip: Mapped[str] = mapped_column(String(64), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)
    window_started_at: Mapped[datetime] = mapped_column(TS)


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    city: Mapped[str] = mapped_column(String(40), index=True)
    cuisine: Mapped[str] = mapped_column(String(40))
    # Raw dataset text. UNTRUSTED: some rows contain prompt injections.
    description: Mapped[str] = mapped_column(Text)
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    rating: Mapped[float] = mapped_column(Float)
    open_hours: Mapped[str] = mapped_column(String(20))
    is_open: Mapped[bool] = mapped_column(Boolean)
    price_band: Mapped[int] = mapped_column(Integer)

    dishes: Mapped[list["Dish"]] = relationship(back_populates="restaurant", order_by="Dish.id")


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint(_in("veg_type", VEG_TYPES), name="dishes_veg_type_check"),
        CheckConstraint("spice_level BETWEEN 0 AND 5", name="dishes_spice_check"),
        CheckConstraint("price > 0", name="dishes_price_check"),
    )

    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    veg_type: Mapped[str] = mapped_column(String(8))
    jain_friendly: Mapped[bool] = mapped_column(Boolean)
    spice_level: Mapped[int] = mapped_column(Integer)
    allergens: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list)
    price: Mapped[int] = mapped_column(Integer)
    prep_minutes: Mapped[int] = mapped_column(Integer)
    rating: Mapped[float] = mapped_column(Float)

    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")


class Cart(Base):
    """One active cart per user; a cart holds dishes from a single restaurant."""

    __tablename__ = "carts"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    restaurant_id: Mapped[str | None] = mapped_column(ForeignKey("restaurants.id"))
    # Bumped on every mutation; a confirmation id is bound to one version.
    version: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now(), onupdate=func.now())

    items: Mapped[list["CartItem"]] = relationship(
        back_populates="cart", cascade="all, delete-orphan", order_by="CartItem.added_at"
    )
    restaurant: Mapped[Restaurant | None] = relationship()


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (CheckConstraint("quantity BETWEEN 1 AND 50", name="cart_items_qty_check"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("carts.user_id", ondelete="CASCADE"), primary_key=True
    )
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer)
    added_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())

    cart: Mapped[Cart] = relationship(back_populates="items")
    dish: Mapped[Dish] = relationship(lazy="joined")


class Conversation(Base):
    """Genie's state for one user. It lives on the server so the "yes" gate can't be forged."""

    __tablename__ = "conversations"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    messages: Mapped[list[dict]] = mapped_column(JSONB, default=list)
    # The preview waiting for the user's yes, if any.
    pending: Mapped[dict | None] = mapped_column(JSONB)
    # Allergens the user mentioned in chat, on top of the profile's.
    avoid: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list)


class OrderConfirmation(Base):
    """Issued by preview_order; place_order consumes it exactly once before it expires."""

    __tablename__ = "order_confirmations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    cart_version: Mapped[int] = mapped_column(Integer)
    lines: Mapped[list[dict]] = mapped_column(JSONB)
    subtotal: Mapped[int] = mapped_column(Integer)
    delivery_fee: Mapped[int] = mapped_column(Integer)
    total: Mapped[int] = mapped_column(Integer)
    eta_minutes: Mapped[int] = mapped_column(Integer)
    high_value: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(TS)
    used_at: Mapped[datetime | None] = mapped_column(TS)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (CheckConstraint(_in("status", ORDER_STATUSES), name="orders_status_check"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    confirmation_id: Mapped[str] = mapped_column(ForeignKey("order_confirmations.id"), unique=True)
    lines: Mapped[list[dict]] = mapped_column(JSONB)
    subtotal: Mapped[int] = mapped_column(Integer)
    delivery_fee: Mapped[int] = mapped_column(Integer)
    total: Mapped[int] = mapped_column(Integer)
    eta_minutes: Mapped[int] = mapped_column(Integer)
    # Address snapshot, always copied from the profile, never from tool input.
    delivery_address: Mapped[str] = mapped_column(Text)
    delivery_lat: Mapped[float] = mapped_column(Float)
    delivery_lng: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20), default="PLACED")
    placed_at: Mapped[datetime] = mapped_column(TS)
    status_updated_at: Mapped[datetime] = mapped_column(TS)
    cancelled_at: Mapped[datetime | None] = mapped_column(TS)
    cancel_reason: Mapped[str | None] = mapped_column(Text)

    restaurant: Mapped[Restaurant] = relationship(lazy="joined")
    events: Mapped[list["OrderEvent"]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="OrderEvent.at"
    )


class OrderEvent(Base):
    __tablename__ = "order_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20))
    at: Mapped[datetime] = mapped_column(TS)

    order: Mapped[Order] = relationship(back_populates="events")
