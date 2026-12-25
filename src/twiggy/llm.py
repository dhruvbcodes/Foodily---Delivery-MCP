"""One streamed chat completion, falling back to the next model when one is rate limited."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

import openai

from twiggy.config import get_settings

MAX_WAIT_SECONDS = 15
log = logging.getLogger(__name__)


class LLMUnavailable(Exception):
    """Every configured model failed or is rate limited."""


@dataclass
class Completion:
    model: str
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


async def complete(messages: list[dict], tools: list[dict], on_text: Callable[[str], None]) -> Completion:
    s = get_settings()
    if not s.groq_api_key:
        raise LLMUnavailable("GROQ_API_KEY is not set")
    async with openai.AsyncOpenAI(
        api_key=s.groq_api_key, base_url=s.llm_base_url, max_retries=0, timeout=30
    ) as client:
        for last_round in (False, True):
            waits = []
            for model in s.llm_models.split(","):
                out = Completion(model=model.strip())
                try:
                    await _stream(client, out, messages, tools, on_text)
                    return out
                except openai.APIError as e:
                    log.warning("%s failed: %s", out.model, e)
                    if out.text:  # already on the user's screen, so a retry would repeat it
                        raise LLMUnavailable("stream broke") from e
                    if isinstance(e, openai.RateLimitError):
                        waits.append(float(e.response.headers.get("retry-after", 60)))
            # Per-minute limits clear in seconds; a daily limit does not, so don't wait for that.
            if last_round or not waits or min(waits) > MAX_WAIT_SECONDS:
                raise LLMUnavailable("no model available")
            await asyncio.sleep(min(waits) + 0.5)


async def _stream(client, out: Completion, messages, tools, on_text) -> None:
    stream = await client.chat.completions.create(
        model=out.model,
        messages=messages,
        tools=tools,
        temperature=0.2,
        reasoning_effort="low",
        max_completion_tokens=900,  # Groq counts this against the per-minute token limit
        stream=True,
        stream_options={"include_usage": True},
    )
    calls: dict[int, dict] = {}
    async for chunk in stream:
        if chunk.usage:
            out.input_tokens = chunk.usage.prompt_tokens
            out.output_tokens = chunk.usage.completion_tokens
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta.content:
            out.text += delta.content
            on_text(delta.content)
        for part in delta.tool_calls or []:
            call = calls.setdefault(
                part.index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
            )
            call["id"] = part.id or call["id"]
            call["function"]["name"] += part.function.name or ""
            call["function"]["arguments"] += part.function.arguments or ""
    out.tool_calls = list(calls.values())
