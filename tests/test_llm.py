import asyncio
from types import SimpleNamespace as NS

import httpx
import openai
import pytest

from twiggy import llm
from twiggy.config import Settings


@pytest.fixture
def providers(monkeypatch):
    """Two models, one per provider. Set fake[model] to the exception it raises, if any."""
    settings = Settings(groq_api_key="a", gemini_api_key="b", llm_models="groq:one,gemini:two")
    monkeypatch.setattr(llm, "get_settings", lambda: settings)
    monkeypatch.setattr(llm, "MAX_WAIT_SECONDS", 0)
    failures, seen = {}, {}

    async def stream(client, effort, out, messages, tools, on_text):
        seen[out.model] = messages
        if out.model in failures:
            raise failures[out.model]
        out.text = "hi"

    monkeypatch.setattr(llm, "_stream", stream)
    return NS(failures=failures, seen=seen)


def rate_limited():
    response = httpx.Response(429, headers={"retry-after": "30"}, request=httpx.Request("POST", "http://x"))
    return openai.RateLimitError("busy", response=response, body=None)


CALL = {"id": "c1", "type": "function", "function": {"name": "view_cart", "arguments": "{}"}}
HISTORY = [{"role": "assistant", "content": "", "tool_calls": [CALL]}]


def complete():
    return asyncio.run(llm.complete(HISTORY, [], lambda _: None))


def test_first_model_wins(providers):
    assert complete().model == "one"
    assert providers.seen == {"one": HISTORY}


def test_falls_back_to_gemini_with_a_signature(providers):
    providers.failures["one"] = rate_limited()
    assert complete().model == "two"
    assert "extra_content" in providers.seen["two"][0]["tool_calls"][0]
    assert "extra_content" not in CALL


def test_gives_up_when_all_are_limited(providers):
    providers.failures.update(one=rate_limited(), two=rate_limited())
    with pytest.raises(llm.LLMUnavailable):
        complete()


def test_tool_calls_without_an_index_stay_separate():
    def part(name):
        return NS(index=None, id=name, function=NS(name=name, arguments="{}"))

    async def chunks():
        for name in ("view_cart", "get_menu"):
            yield NS(usage=None, choices=[NS(delta=NS(content=None, tool_calls=[part(name)]))])

    async def create(**_):
        return chunks()

    out = llm.Completion(model="m")
    client = NS(chat=NS(completions=NS(create=create)))
    asyncio.run(llm._stream(client, "low", out, [], [], lambda _: None))
    assert [c["function"]["name"] for c in out.tool_calls] == ["view_cart", "get_menu"]


@pytest.mark.parametrize(
    "segments,text",
    [
        ([(" Masala dosa,", 0.01), (" no peanuts.", 0.02)], "Masala dosa, no peanuts."),
        ([(" Thank you for watching.", 0.96)], ""),
        ([(" .", 0.28)], ""),
    ],
)
def test_transcribe_ignores_silence(monkeypatch, providers, segments, text):
    async def create(**_):
        return NS(segments=[NS(text=t, no_speech_prob=p) for t, p in segments])

    class Client:
        audio = NS(transcriptions=NS(create=create))

        def __init__(self, **_): ...
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_): ...

    monkeypatch.setattr(openai, "AsyncOpenAI", Client)
    assert asyncio.run(llm.transcribe(b"...", "audio/webm")) == text
