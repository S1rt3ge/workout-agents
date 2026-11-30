"""Application configuration."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ANTHROPIC_BASE_URL = "https://api.anthropic.com"
ANTHROPIC_MODEL = "claude-sonnet-5-5"
ANTHROPIC_VERSION = "2026-10-21"
ANTHROPIC_EFFORT = "high"
# Same per-call output ceiling as the evaluated Ollama runs (num_predict).
ANTHROPIC_MAX_TOKENS = 12288


class Settings(BaseSettings):
    """Environment-backed settings for the workout-agent service."""

    mongodb_uri: str = Field(default="mongodb://localhost:27017", alias="MONGODB_URI")
    mongodb_db_name: str = Field(default="workout_agent", alias="MONGODB_DB_NAME")

    ollama_base_url: str = Field(default="http://localhost:11434", alias="OLLAMA_BASE_URL")
    ollama_dev_model: str = Field(default="qwen2.5:1.5b", alias="OLLAMA_DEV_MODEL")
    ollama_eval_model: str = Field(default="qwen2.5:1.5b", alias="OLLAMA_EVAL_MODEL")
    ollama_embedding_model: str = Field(default="nomic-embed-text", alias="OLLAMA_EMBEDDING_MODEL")
    ollama_timeout_seconds: float = Field(default=600.0, alias="OLLAMA_TIMEOUT_SECONDS")
    disable_llm_calls: bool = Field(default=False, alias="DISABLE_LLM_CALLS")
    # The Anthropic key is read from the process environment only (ANTHROPIC_API_KEY).
    llm_provider: Literal["ollama", "anthropic"] = Field(default="ollama", alias="LLM_PROVIDER")
    anthropic_base_url: str = Field(default=ANTHROPIC_BASE_URL, alias="ANTHROPIC_BASE_URL")
    anthropic_model: str = Field(default=ANTHROPIC_MODEL, alias="ANTHROPIC_MODEL")
    anthropic_version: str = Field(default=ANTHROPIC_VERSION, alias="ANTHROPIC_VERSION")
    anthropic_max_tokens: int = Field(default=ANTHROPIC_MAX_TOKENS, alias="ANTHROPIC_MAX_TOKENS")
    anthropic_effort: str = Field(default=ANTHROPIC_EFFORT, alias="ANTHROPIC_EFFORT")

    # 1.2 reproduces the evaluated behaviour; 2.0 turns on the knowledge-base 2.0 changes.
    protocol_version: Literal["1.2", "2.0"] = Field(default="1.2", alias="PROTOCOL_VERSION")
    # Unset: catalog under protocol 2.0, exact under 1.2.
    constraint_mapping: Literal["exact", "catalog"] | None = Field(
        default=None, alias="CONSTRAINT_MAPPING"
    )

    api_env: str = Field(default="development", alias="API_ENV")
    use_vector_search: bool = Field(default=False, alias="USE_VECTOR_SEARCH")
    max_risk_retries: int = Field(default=2, alias="MAX_RISK_RETRIES")
    # fixed_cycle reproduces v1.2 (feedback unused); adaptive is the version 2.0 progression.
    progression_mode: Literal["fixed_cycle", "adaptive"] = Field(
        default="adaptive", alias="PROGRESSION_MODE"
    )
    exercise_vector_index_name: str = Field(
        default="exercise_embedding_index",
        alias="MONGODB_EXERCISE_VECTOR_INDEX",
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""

    return Settings()
