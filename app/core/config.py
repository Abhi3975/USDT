"""Application settings, loaded from environment variables (and an optional .env file)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "USDT Wallet Backend"
    environment: Literal["development", "test", "staging", "production"] = "development"

    database_url: str = "postgresql+asyncpg://usdt:usdt@localhost:5433/usdt"
    redis_url: str | None = None

    # JWT access tokens. The secret has no default on purpose: it must be supplied.
    jwt_secret: SecretStr
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_issuer: str = "usdt-wallet-backend"
    jwt_audience: str = "usdt-wallet-app"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    refresh_token_ttl_seconds: int = Field(default=30 * 24 * 3600, ge=3600)

    # Wallet ownership challenges are bound to this domain and URI and expire quickly.
    app_domain: str = "localhost"
    app_uri: str = "http://localhost:8000"
    wallet_challenge_ttl_seconds: int = Field(default=300, ge=60, le=1800)
    wallet_challenge_max_attempts: int = Field(default=5, ge=1, le=20)

    # Rate limits (requests per window, per client IP and per account where relevant).
    rate_limit_window_seconds: int = 60
    rate_limit_auth_per_window: int = 10
    rate_limit_challenge_per_window: int = 20

    # Only enable behind a proxy you control, otherwise clients can spoof their IP.
    trust_proxy_headers: bool = False
    cors_origins: list[str] = []

    @model_validator(mode="after")
    def _check_production_safety(self) -> "Settings":
        secret = self.jwt_secret.get_secret_value()
        if len(secret) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        if self.environment in ("staging", "production") and not self.app_uri.startswith(
            "https://"
        ):
            raise ValueError("APP_URI must use https:// outside development")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
