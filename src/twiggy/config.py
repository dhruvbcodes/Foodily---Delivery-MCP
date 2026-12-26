from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://localhost:5432/twiggy"

    # Order simulator: seconds spent in each stage before advancing.
    order_stage_seconds: int = 30
    # preview_order confirmation ids expire after this many seconds.
    confirmation_ttl_seconds: int = 600
    # Respect open_hours (IST) on top of the dataset's is_open flag.
    enforce_open_hours: bool = True
    # Totals above this need a second, explicit confirmation.
    high_value_threshold: int = 2000

    session_ttl_days: int = 14
    api_token_ttl_days: int = 30

    # Flat delivery fee in rupees. 0 keeps "under ₹300" unambiguous: subtotal == total.
    delivery_fee: int = 0

    # Genie's models as provider:model, tried in order when one is rate limited. See PROVIDERS in llm.py.
    groq_api_key: str = ""
    gemini_api_key: str = ""
    llm_models: str = (
        "groq:openai/gpt-oss-120b,groq:openai/gpt-oss-20b,groq:qwen/qwen3.8-27b,"
        "gemini:gemini-3.5-flash-lite,gemini:gemini-3.1-flash-lite"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def normalize_db_url(url: str) -> str:
    """Accept plain postgres:// URLs (as Neon hands them out) and use the psycopg driver."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url
