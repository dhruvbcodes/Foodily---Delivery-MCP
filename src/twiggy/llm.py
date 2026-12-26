"""One streamed chat completion, falling back to the next model when one is rate limited."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

import openai

from twiggy.config import get_settings

PROVIDERS = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
}
MAX_WAIT_SECONDS = 15
MAX_SILENCE = 0.6  # Whisper invents words for silence, but scores it above this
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
    waited: float = 0.0  # seconds spent waiting out rate limits


async def complete(messages: list[dict], tools: list[dict], on_text: Callable[[str], None]) -> Completion:
    s = get_settings()
    keys = {"groq": s.groq_api_key, "gemini": s.gemini_api_key}
    models = [m.strip().split(":", 1) for m in s.llm_models.split(",")]
    waited = 0.0
    for last_round in (False, False, True):
        waits = []
        for provider, model in models:
            if not keys[provider]:
                continue
            out = Completion(model=model, waited=waited)
            try:
                async with openai.AsyncOpenAI(
                    api_key=keys[provider], base_url=PROVIDERS[provider], max_retries=0, timeout=10
                ) as client:
                    # Gemini at "low" sometimes put its reasoning into the reply.
                    effort = "minimal" if provider == "gemini" else "low"
                    await _stream(client, effort, out, _for_provider(provider, messages), tools, on_text)
                return out
            except openai.APIError as e:
                log.warning("%s failed: %s", model, e)
                if out.text:  # already on the user's screen, so a retry would repeat it
                    raise LLMUnavailable("stream broke") from e
                if isinstance(e, openai.RateLimitError):
                    waits.append(float(e.response.headers.get("retry-after", 60)))
        # Per-minute limits clear in seconds; a daily limit does not, so don't wait for that.
        if last_round or not waits or min(waits) > MAX_WAIT_SECONDS:
            break
        pause = min(waits) + 0.5
        waited += pause
        await asyncio.sleep(pause)
    raise LLMUnavailable("no model available")


def _for_provider(provider: str, messages: list[dict]) -> list[dict]:
    """Gemini rejects tool calls that lack its own signature, which another model's calls never have.
    This is the value it accepts for history that came from elsewhere."""
    if provider != "gemini":
        return messages
    skip = {"google": {"thought_signature": "skip_thought_signature_validator"}}
    return [
        {**m, "tool_calls": [{**c, "extra_content": skip} for c in m["tool_calls"]]}
        if "tool_calls" in m
        else m
        for m in messages
    ]


async def _stream(client, effort: str, out: Completion, messages, tools, on_text) -> None:
    stream = await client.chat.completions.create(
        model=out.model,
        messages=messages,
        tools=tools,
        temperature=0.2,
        reasoning_effort=effort,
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
            # Gemini sends each call whole and without an index.
            index = len(calls) if part.index is None else part.index
            call = calls.setdefault(
                index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
            )
            call["id"] = part.id or call["id"]
            call["function"]["name"] += part.function.name or ""
            call["function"]["arguments"] += part.function.arguments or ""
    out.tool_calls = list(calls.values())


async def transcribe(audio: bytes, content_type: str) -> str:
    """Speech to text. Returns "" if nobody spoke."""
    s = get_settings()
    if not s.groq_api_key:
        raise LLMUnavailable("GROQ_API_KEY is not set")
    extension = content_type.partition("/")[2].partition(";")[0]  # "audio/webm;codecs=opus" -> "webm"
    try:
        async with openai.AsyncOpenAI(
            api_key=s.groq_api_key, base_url=PROVIDERS["groq"], max_retries=0, timeout=20
        ) as client:
            heard = await client.audio.transcriptions.create(
                model="whisper-large-v3",  # the turbo model can't tell silence from speech
                file=(f"speech.{extension}", audio),
                # "en" writes Hinglish in Latin letters and Hindi as English, which the guardrails can read.
                language="en",
                temperature=0,
                response_format="verbose_json",
            )
    except openai.APIError as e:
        log.warning("transcription failed: %s", e)
        raise LLMUnavailable("transcription failed") from e
    spoken = [s.text for s in heard.segments or [] if s.no_speech_prob < MAX_SILENCE]
    text = "".join(spoken).strip()
    return text if any(c.isalnum() for c in text) else ""
