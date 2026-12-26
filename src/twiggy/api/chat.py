"""Genie's chat endpoints and live order tracking, streamed as server-sent events."""

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field

from twiggy import genie, llm
from twiggy.api.deps import token_from_request
from twiggy.api.routes import DB, Me, track
from twiggy.db import session_scope
from twiggy.errors import TwiggyError
from twiggy.models import Conversation, User
from twiggy.moment import moment
from twiggy.schemas import OrderOut
from twiggy.services import catalog, orders

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["genie"])

TRACK_POLL_SECONDS = 2
MAX_AUDIO_BYTES = 2_000_000


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)


@router.get("/chat")
def history(user: Me, session: DB):
    """Past messages, plus what the empty state shows: the moment, ideas for it, and the usual order."""
    now = moment(user.city)
    open_now = catalog.search_restaurants(session, user, catalog.SearchFilters(limit=25)).restaurants
    chat = session.get(Conversation, user.id)
    usual = orders.usual_order(session, user)
    return {
        "messages": [
            {"role": m["role"], "content": m["content"]}
            for m in (chat.messages if chat else [])
            if m["role"] != "tool" and m["content"]
        ],
        "usual": usual and usual.restaurant.name,
        "moment": now.label,
        "ideas": now.ideas({r.cuisine for r in open_now}),
    }


@router.delete("/chat", status_code=204)
def reset(user: Me, session: DB):
    if chat := session.get(Conversation, user.id):
        session.delete(chat)


@router.post("/chat", response_class=EventSourceResponse)
async def send(body: ChatIn, request: Request, user: Me):
    queue: asyncio.Queue = asyncio.Queue()

    async def work():
        try:
            await genie.run_turn(
                token_from_request(request), user.id, body.message, lambda *event: queue.put_nowait(event)
            )
        except Exception:
            log.exception("chat turn failed")
            queue.put_nowait(("error", {"message": "Something broke on our side. Please try again."}))
        queue.put_nowait(None)

    # A separate task, so that closing the tab can't stop an order halfway.
    task = asyncio.create_task(work())
    while event := await queue.get():
        yield ServerSentEvent(event=event[0], data=event[1])
    await task


@router.post("/voice")
async def voice(request: Request, user: Me):
    """Turn a recording (the raw request body) into text for the user to send as a message."""
    audio = await request.body()
    if len(audio) > MAX_AUDIO_BYTES:
        raise TwiggyError("AUDIO_TOO_LONG", "That recording is too long. Keep it under 30 seconds.", 413)
    try:
        return {"text": await llm.transcribe(audio, request.headers.get("content-type", "audio/webm"))}
    except llm.LLMUnavailable as e:
        raise TwiggyError("VOICE_UNAVAILABLE", "Voice isn't available right now. Please type it.", 503) from e


def _track(user_id, order_id: str) -> OrderOut:
    with session_scope() as session:
        return orders.track_order(session, session.get(User, user_id), order_id)


@router.get("/orders/{order_id}/events", response_class=EventSourceResponse)
async def order_events(order: Annotated[OrderOut, Depends(track)], user: Me):
    """Push the order each time its status changes, until it is delivered or cancelled."""
    yield ServerSentEvent(data=order)
    while order.status not in ("DELIVERED", "CANCELLED"):
        await asyncio.sleep(TRACK_POLL_SECONDS)
        latest = await asyncio.to_thread(_track, user.id, order.order_id)
        if latest.status != order.status:
            yield ServerSentEvent(data=latest)
        order = latest
