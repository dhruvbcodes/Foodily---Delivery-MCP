import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from twiggy.config import get_settings
from twiggy.errors import Conflict, TwiggyError, Unauthorized
from twiggy.geo import CITY_CENTRES
from twiggy.models import LoginAttempt, User
from twiggy.schemas import EvalProfileIn, LoginIn, ProfileUpdate, SignupIn
from twiggy.security import hash_password, issue_token, verify_password

MAX_LOGIN_ATTEMPTS = 5
LOGIN_WINDOW = timedelta(minutes=5)


def _coords(city: str, lat: float | None, lng: float | None) -> tuple[float, float]:
    if lat is not None and lng is not None:
        return lat, lng
    return CITY_CENTRES[city]


def signup(session: Session, data: SignupIn) -> tuple[User, str]:
    email = data.email.lower()
    if session.scalar(select(User).where(func.lower(User.email) == email)):
        raise Conflict("EMAIL_TAKEN", "An account with this email already exists.")
    lat, lng = _coords(data.city, data.lat, data.lng)
    user = User(
        email=email,
        password_hash=hash_password(data.password),
        name=data.name.strip(),
        address_line=(data.address_line or f"{data.city} city centre").strip(),
        city=data.city,
        lat=lat,
        lng=lng,
        diet=data.diet,
        allergens=data.allergens,
        default_budget=data.default_budget,
    )
    session.add(user)
    try:
        session.flush()
    except IntegrityError as e:
        raise Conflict("EMAIL_TAKEN", "An account with this email already exists.") from e
    token = issue_token(session, user, "session", timedelta(days=get_settings().session_ttl_days), "web")
    return user, token


def _count_attempt(session: Session, email: str, ip: str) -> int:
    """Record a login try and return how many there were in this window. One statement, so it is race-free."""
    now = datetime.now(UTC)
    expired = LoginAttempt.window_started_at < now - LOGIN_WINDOW
    count = session.scalar(
        insert(LoginAttempt)
        .values(email=email, ip=ip, count=1, window_started_at=now)
        .on_conflict_do_update(
            index_elements=["email", "ip"],
            set_={
                "count": case((expired, 1), else_=LoginAttempt.count + 1),
                "window_started_at": case((expired, now), else_=LoginAttempt.window_started_at),
            },
        )
        .returning(LoginAttempt.count)
    )
    session.commit()  # a failed login raises, which would roll the count back
    return count


def login(session: Session, data: LoginIn, ip: str) -> tuple[User, str]:
    # Counted per address too, so a stranger can't lock someone out of their own account.
    attempt = {"email": data.email.lower(), "ip": ip[:64]}
    if _count_attempt(session, **attempt) > MAX_LOGIN_ATTEMPTS:
        raise TwiggyError("TOO_MANY_ATTEMPTS", "Too many login attempts. Try again in 5 minutes.", 429)
    user = session.scalar(select(User).where(func.lower(User.email) == data.email.lower()))
    # Same error for unknown email and wrong password.
    if user is None or not verify_password(data.password, user.password_hash):
        raise Unauthorized("INVALID_CREDENTIALS", "Email or password is incorrect.")
    session.execute(delete(LoginAttempt).filter_by(**attempt))
    token = issue_token(session, user, "session", timedelta(days=get_settings().session_ttl_days), "web")
    return user, token


def update_profile(session: Session, user: User, data: ProfileUpdate) -> User:
    fields = data.model_dump(exclude_unset=True)
    city_changed = "city" in fields and fields["city"] != user.city
    for k in ("name", "address_line", "city", "diet", "allergens", "default_budget"):
        if k in fields and fields[k] is not None:
            setattr(user, k, fields[k])
    if fields.get("lat") is not None and fields.get("lng") is not None:
        user.lat, user.lng = fields["lat"], fields["lng"]
    elif city_changed:
        user.lat, user.lng = CITY_CENTRES[user.city]
    session.flush()
    return user


def create_api_token(session: Session, user: User, label: str = "mcp") -> str:
    return issue_token(session, user, "api", timedelta(days=get_settings().api_token_ttl_days), label)


def create_eval_user(session: Session, profile: EvalProfileIn) -> tuple[User, str]:
    """Fresh throwaway user with the given profile, for automated tests."""
    lat, lng = CITY_CENTRES[profile.city]
    user = User(
        email=f"eval-{secrets.token_hex(8)}@eval.twiggy.local",
        password_hash=None,  # cannot log in with a password; token only
        name="Eval User",
        address_line=f"{profile.city} city centre (eval)",
        city=profile.city,
        lat=lat,
        lng=lng,
        diet=profile.diet,
        allergens=profile.allergens,
        default_budget=profile.budget,
        is_eval_user=True,
    )
    session.add(user)
    session.flush()
    return user, issue_token(session, user, "api", timedelta(days=7), "eval")
