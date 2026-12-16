"""Centralized configuration loaded from environment variables.

Uses pydantic-settings so all config is typed, validated, and testable.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class UpstoxSettings(BaseSettings):
    # env_file is set here too (not only on the top-level Settings): nested models
    # are built via default_factory, which reads os.environ but NOT the parent's
    # .env unless each declares it. Without this, UPSTOX_* values in .env are lost.
    model_config = SettingsConfigDict(env_prefix="UPSTOX_", env_file=".env", extra="ignore")

    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = "http://localhost:8000/auth/upstox/callback"
    sandbox: bool = True
    sandbox_access_token: str = ""
    access_token: str = ""


class PostgresSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="POSTGRES_", env_file=".env", extra="ignore")

    host: str = "localhost"
    port: int = 5432
    db: str = "upshot"
    user: str = "upshot"
    password: str = "upshot"

    @property
    def dsn(self) -> str:
        return (
            f"postgresql+psycopg://{self.user}:{self.password}"
            f"@{self.host}:{self.port}/{self.db}"
        )


class RedisSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="REDIS_", env_file=".env", extra="ignore")

    host: str = "localhost"
    port: int = 6379
    db: int = 0

    @property
    def url(self) -> str:
        return f"redis://{self.host}:{self.port}/{self.db}"


class RiskSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RISK_", env_file=".env", extra="ignore")

    max_position_exposure_pct: float = Field(default=25.0, gt=0, le=100)
    max_sector_exposure_pct: float = Field(default=40.0, gt=0, le=100)
    max_capital_allocation_pct: float = Field(default=80.0, gt=0, le=100)
    max_order_quantity: int = Field(default=0, ge=0)
    min_candle_volume: int = Field(default=0, ge=0)
    min_avg_turnover: float = Field(default=0.0, ge=0.0)
    max_data_age_seconds: float = Field(default=60.0, ge=0.0)
    max_risk_per_trade_amount: float = Field(default=0.0, ge=0.0)


class ExecutionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EXECUTION_", env_file=".env", extra="ignore")

    slippage_pct: float = Field(default=0.0005, ge=0.0)
    enforce_eod_square_off: bool = True
    trailing_stop: bool = False
    reconcile_every_ticks: int = Field(default=50, ge=0)
    reconcile_with_broker: bool = False
    order_poll_attempts: int = Field(default=3, ge=0)
    order_poll_interval_seconds: float = Field(default=0.5, ge=0.0)
    cancel_unfilled_after_polls: bool = False
    flatten_on_exit: bool = False
    reports_dir: str = ".reports"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    log_level: str = "INFO"
    initial_capital: float = Field(default=10_000.0, gt=0)

    upstox: UpstoxSettings = Field(default_factory=UpstoxSettings)
    postgres: PostgresSettings = Field(default_factory=PostgresSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    risk: RiskSettings = Field(default_factory=RiskSettings)
    execution: ExecutionSettings = Field(default_factory=ExecutionSettings)


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
