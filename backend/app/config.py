import ipaddress
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from trading.market.symbols import parse_watchlist


class Settings(BaseSettings):
    app_env: str = "development"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://trading:trading@localhost:55432/trading"
    redis_url: str = "redis://localhost:56379/0"
    broker_mode: Literal["paper"] = "paper"
    enable_trading: bool = False
    enable_live_trading: bool = False
    risk_per_trade: float = Field(default=0.01, gt=0, le=1)
    max_position_fraction: float = Field(default=0.10, gt=0, le=1)
    max_portfolio_exposure_fraction: float = Field(default=0.80, gt=0, le=1)
    max_open_positions: int = Field(default=10, ge=1)
    max_daily_loss_fraction: float = Field(default=0.02, gt=0, le=1)
    max_drawdown_fraction: float = Field(default=0.15, gt=0, le=1)
    symbol_cooldown_seconds: int = Field(default=3600, ge=0)
    api_auth_enabled: bool = False
    api_key: SecretStr | None = None
    cors_allowed_origins: str = "http://localhost:5173"
    rate_limit_requests: int = Field(default=120, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)
    # Comma-separated proxy addresses or networks whose X-Forwarded-For header is
    # trusted to name the client. Empty: use the connecting address, as without a proxy.
    trusted_proxy_ips: str = ""
    # Comma-separated .NS/.BO symbols the worker refreshes from Yahoo Finance after
    # each session and monitoring checks for staleness. Empty: no daily refresh.
    market_data_watchlist: str = ""
    # LLM research through the Anthropic API. Off by default: with it off, or
    # when a call fails, the platform uses its rule-based research instead.
    # Credentials: ANTHROPIC_API_KEY, or the Anthropic SDK's own sources (for
    # example an `ant auth login` profile) when it is empty.
    llm_enabled: bool = False
    llm_model: str = Field(default="claude-opus-5-6", min_length=1, max_length=100)
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    llm_max_tokens: int = Field(default=16_000, ge=256, le=64_000)
    llm_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    # Estimated US dollars of LLM calls allowed per day (from midnight India time).
    # At or over it, research uses the rule-based path; 0 blocks every call.
    llm_daily_budget_usd: float = Field(default=5.0, ge=0, le=10_000)
    anthropic_api_key: SecretStr | None = None

    @field_validator("anthropic_api_key", mode="before")
    @classmethod
    def blank_api_key_is_unset(cls, value: object) -> object:
        # Docker Compose passes unset variables through as empty strings.
        return None if isinstance(value, str) and not value.strip() else value

    @property
    def watchlist(self) -> list[str]:
        return parse_watchlist(self.market_data_watchlist)

    @model_validator(mode="after")
    def validate_watchlist(self) -> Self:
        try:
            parse_watchlist(self.market_data_watchlist)
        except ValueError as error:
            raise ValueError(f"MARKET_DATA_WATCHLIST: {error}") from error
        return self

    @property
    def trusted_proxies(self) -> list[str]:
        return [item.strip() for item in self.trusted_proxy_ips.split(",") if item.strip()]

    @model_validator(mode="after")
    def validate_trusted_proxies(self) -> Self:
        for proxy in self.trusted_proxies:
            if proxy == "*":
                # Trusting everyone would let any client choose its rate-limit identity.
                raise ValueError("TRUSTED_PROXY_IPS must list specific proxy addresses, not *")
            try:
                ipaddress.ip_network(proxy)
            except ValueError as error:
                raise ValueError(
                    f"TRUSTED_PROXY_IPS entry {proxy!r} is not an IP address or network"
                ) from error
        return self

    @model_validator(mode="after")
    def validate_api_auth(self) -> Self:
        production = self.app_env.lower() in {"production", "prod"}
        if production and not self.api_auth_enabled:
            raise ValueError("API_AUTH_ENABLED must be true in production")
        if self.api_auth_enabled and (
            self.api_key is None or len(self.api_key.get_secret_value()) < 32
        ):
            raise ValueError("API_KEY must contain at least 32 characters when API auth is enabled")
        return self

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
