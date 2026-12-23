from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from twiggy.db import get_session
from twiggy.models import User
from twiggy.security import user_from_token

SESSION_COOKIE = "twiggy_session"


def token_from_request(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(SESSION_COOKIE)


def current_user(
    request: Request, session: Annotated[Session, Depends(get_session, scope="function")]
) -> User:
    return user_from_token(session, token_from_request(request))
