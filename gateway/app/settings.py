from enum import StrEnum
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings


class ProviderMode(StrEnum):
    FAKE = "fake"  # only local addresses are allowed, so nothing can spend real quota
    LIVE = "live"  # real providers are added


class Settings(BaseSettings):
    """Read from environment variables with the same names, in capitals."""

    database_url: SecretStr
    redis_url: SecretStr
    admin_token: SecretStr = Field(min_length=16)

    provider_mode: ProviderMode = ProviderMode.FAKE
    models_file: Path = Path("config/models.toml")
    live_models_file: Path = Path("config/models.live.toml")  # added only in live mode
    groq_api_key: SecretStr = SecretStr("")
    openrouter_api_key: SecretStr = SecretStr("")

    connect_timeout_seconds: float = Field(default=2, gt=0)  # opening the connection
    read_timeout_seconds: float = Field(default=30, gt=0)  # silence between two pieces of data
    total_timeout_seconds: float = Field(default=60, gt=0)  # a whole call without streaming
    first_token_timeout_seconds: float = Field(default=30, gt=0)  # until a stream really starts
    stream_timeout_seconds: float = Field(default=300, gt=0)  # a whole streamed reply
    pool_timeout_seconds: float = Field(default=2, gt=0)  # waiting for one of our own connections
    max_provider_connections: int = Field(default=100, gt=0)

    max_retries: int = Field(default=2, ge=0, le=5)  # extra tries on the same provider
    retry_window_seconds: float = Field(default=60, gt=0)  # no new try starts after this

    breaker_failures: int = Field(default=5, ge=0)  # in a row; 0 turns the breaker off
    breaker_pause_seconds: float = Field(default=30, gt=0)

    cache_ttl_seconds: int = Field(default=3600, ge=0)  # 0 turns the cache off

    hide_private_data: bool = True  # phone numbers, emails, Aadhaar and PAN, from providers

    demo_page: bool = True  # a public page with pretend providers

    db_pool_size: int = Field(default=5, gt=0)
    db_connect_seconds: float = Field(default=2, gt=0)  # a sleeping Neon needs longer to wake up
    redis_connect_seconds: float = Field(default=1, gt=0)
