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

    # Blockchain RPC endpoints, tried in order with failover. RPC_URLS (JSON) overrides per network,
    # e.g. {"ethereum": ["https://eth-mainnet.g.alchemy.com/v2/KEY", "https://..."]}.
    # The defaults are free public endpoints without credentials: fine for development and
    # testnets, too rate-limited for production.
    rpc_urls: dict[str, list[str]] = {}
    trongrid_api_key: SecretStr | None = None  # sent only to *.trongrid.io hosts
    rpc_timeout_seconds: float = Field(default=8.0, ge=1, le=60)
    balance_cache_ttl_seconds: int = Field(default=10, ge=0, le=300)
    rate_limit_balance_per_window: int = 60

    # Transaction verification.
    # A submitted hash the chain has never shown is marked DROPPED after this long. EVM mempools can
    # hold a transaction for a long time; TRON transactions expire about a minute after signing.
    drop_after_seconds_evm: int = Field(default=3600, ge=60)
    drop_after_seconds_tron: int = Field(default=300, ge=60)
    intent_ttl_seconds: int = Field(default=900, ge=60, le=3600)  # prepared transfers
    verify_interval_seconds: int = Field(default=10, ge=1)  # worker re-check spacing per tx
    rate_limit_tx_per_window: int = 30

    # Chain listeners and reconciliation.
    listener_poll_seconds: float = Field(default=5.0, gt=0)
    listener_start_lookback_blocks: int = Field(default=50, ge=0)  # where a new cursor starts
    evm_log_range: int = Field(default=1000, ge=1)  # first try; shrinks per provider on refusal
    evm_blocks_per_pass: int = Field(default=2000, ge=1)
    tron_blocks_per_pass: int = Field(default=20, ge=1)
    indexer_keep_blocks: int = Field(default=256, ge=16)  # recent hashes kept for reorg checks
    max_reorg_depth: int = Field(default=128, ge=1)
    reconcile_interval_seconds: int = Field(default=300, ge=10)
    reconcile_max_replay_blocks_evm: int = Field(default=5000, ge=1)
    reconcile_max_replay_blocks_tron: int = Field(default=600, ge=1)
    # Monitoring.
    heartbeat_stale_seconds: int = Field(default=120, ge=10)  # worker silent this long = stalled
    indexer_lag_alert_seconds: int = Field(default=300, ge=10)
    verification_backlog_alert_seconds: int = Field(default=1800, ge=60)
    monitor_interval_seconds: int = Field(default=60, ge=5)
    alert_webhook_url: SecretStr | None = None  # optional ops webhook (e.g. Slack-compatible)
    metrics_token: SecretStr | None = None  # enables GET /metrics with "Authorization: Bearer"

    # Optional WebSocket endpoints (EVM newHeads) used only to wake the listener early.
    ws_urls: dict[str, str] = Field(default_factory=dict)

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


DEFAULT_RPC_URLS: dict[str, list[str]] = {
    "ethereum": ["https://ethereum-rpc.publicnode.com", "https://eth.drpc.org"],
    "ethereum-sepolia": ["https://ethereum-sepolia-rpc.publicnode.com", "https://sepolia.drpc.org"],
    "tron": ["https://api.trongrid.io", "https://tron-rpc.publicnode.com"],
    "tron-nile": ["https://nile.trongrid.io"],
    "bsc": ["https://bsc-rpc.publicnode.com", "https://bsc-dataseed.bnbchain.org"],
    "bsc-testnet": [
        "https://bsc-testnet-rpc.publicnode.com",
        "https://data-seed-prebsc-1-s1.bnbchain.org:8545",
    ],
}


def rpc_urls_for(network_key: str) -> list[str]:
    configured = get_settings().rpc_urls.get(network_key)
    return list(configured) if configured else list(DEFAULT_RPC_URLS.get(network_key, []))


DEFAULT_WS_URLS: dict[str, str] = {
    "ethereum": "wss://ethereum-rpc.publicnode.com",
    "ethereum-sepolia": "wss://ethereum-sepolia-rpc.publicnode.com",
    "bsc": "wss://bsc-rpc.publicnode.com",
    "bsc-testnet": "wss://bsc-testnet-rpc.publicnode.com",
}


def ws_url_for(settings: "Settings", key: str) -> str | None:
    if key in settings.ws_urls:
        return settings.ws_urls[key] or None  # empty string disables
    return DEFAULT_WS_URLS.get(key)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
