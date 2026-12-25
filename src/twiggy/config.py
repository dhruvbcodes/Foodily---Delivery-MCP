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

    # Genie's LLM: any OpenAI-compatible API. Models are tried in order when one is rate limited.
    groq_api_key: str = ""
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_models: str = "openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def normalize_db_url(url: str) -> str:
    """Accept plain postgres:// URLs (as Neon hands them out) and use the psycopg driver."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url
