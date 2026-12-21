"""Central configuration, loaded from environment variables and `.env`."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    gemini_api_key: str = Field(
        default="", validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY")
    )
    gemini_model: str = "gemini-3.8-flash"
    gemini_embedding_model: str = "gemini-embedding-001"
    # Gemini 3 "thinking level": low keeps latency down for interactive use.
    gemini_thinking_level: str | None = "low"
    # None = model default (Google recommends leaving Gemini 3 at its default).
    gemini_temperature: float | None = None

    db_path: Path = ROOT / "db" / "finance.db"
    dictionary_path: Path = ROOT / "db" / "data_dictionary.yaml"
    few_shot_path: Path = ROOT / "core" / "few_shot.yaml"
    embedding_cache_path: Path = ROOT / "db" / ".embedding_cache.json"

    max_rows: int = 1000
    query_timeout_s: float = 5.0
    max_retries: int = 2


@lru_cache
def get_settings() -> Settings:
    return Settings()
