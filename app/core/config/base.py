from functools import lru_cache
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from pydantic import BaseModel, Field, PositiveInt, PostgresDsn, field_validator
from pydantic_settings import (
    BaseSettings,
    SettingsConfigDict
)
from enum import Enum

BASE_DIR = Path(__file__).resolve().parents[3]


class Environment(str, Enum):
    DEV = "dev"
    PROD = "prod"
    TEST = "test"


class AppSettings(BaseModel):
    name: str
    host: str
    secret_key: str
    templates_dir: Path
    discovery_treatment_percent: int = Field(default=50, ge=0, le=100)
    catalog_currency: Literal["USD", "EUR", "RUB"] = "USD"


class DBSettings(BaseModel):
    url: PostgresDsn
    echo: bool
    echo_pool: bool
    pool_size: int
    max_overflow: int
    limit: int
    

class DBTestSettings(BaseModel):
    url: PostgresDsn
    echo: bool = False


class ApiSettings(BaseModel):
    prefix: str
    cors_origins: list[str] = Field(default_factory=list)

    @field_validator("cors_origins")
    @classmethod
    def validate_cors_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or "*" in parsed.netloc
                or origin != f"{parsed.scheme}://{parsed.netloc}"
            ):
                raise ValueError("CORS origins must contain only an HTTP(S) scheme, host and optional port")
        return origins


class AuthSettings(BaseModel):
    max_auth_user_sessions: int
    secure_cookies: bool | None = None


class OtpSettings(BaseModel):
    ttl: PositiveInt
    key: str
    length: PositiveInt
    issue_limit: PositiveInt = 3
    issue_window_seconds: PositiveInt = 900
    max_attempts: PositiveInt = 5


class RabbitMQSettings(BaseModel):
    url: str
    

class CelerySettings(BaseModel):
    url: str
    
    
class SMTPSettings(BaseModel):
    dsn: str
    default_email: str
    no_reply_email: str


class RedisSettings(BaseModel):
    url: str


class JWTAuthSettings(BaseModel):
    private_key_path: Path
    public_key_path: Path
    algorithm: str
    access_token_exp_minute: int
    refresh_token_exp_days: int
    
    type_field: str
    access_token_field: str
    refresh_token_field: str


class QDrantSettings(BaseModel):
    url: str


class ElasticsearchSettings(BaseModel):
    url: str


class OllamaSettings(BaseModel):
    url: str


class GoogleOauthSettings(BaseModel):
    client_id: str
    client_secret: str
    server_metadata: str


class LLMSettings(BaseModel):
    # big chat model (generation with tools)
    base_url: str
    api_key: str
    chat_model: str
    # small model: intent router + lightweight generation (offtopic).
    # Can live on its own provider (e.g. local Ollama); defaults to the main one.
    router_model: str
    router_base_url: str | None = None
    router_api_key: str | None = None
    # generation on the cheap provider (chitchat/offtopic replies).
    # A 3B classifier writes poor Russian — use a slightly bigger model here.
    # Defaults to router_model.
    small_chat_model: str | None = None


class StripeSettings(BaseModel):
    secret_key: str
    webhook_secret: str
    checkout_ttl_minutes: int = Field(default=30, ge=30, le=1440)
    success_url: str = "http://127.0.0.1:8000/api/orders/success?order_id={order_id}"
    cancel_url: str = "http://127.0.0.1:8000/api/orders/cancel?order_id={order_id}"

    @property
    def checkout_request_ttl_minutes(self) -> int:
        # Stripe measures its 30-minute to 24-hour window at session creation.
        return min(max(self.checkout_ttl_minutes, 35), 1439)


class OrderSettings(BaseModel):
    max_active_checkout_orders: PositiveInt = 3
    max_active_checkout_units: PositiveInt = 75


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=False,
        env_nested_delimiter="__",
        env_prefix="FASTAPI__",
        extra='ignore'
    )
    env: Environment = Environment.DEV
    app: AppSettings
    api: ApiSettings
    db: DBSettings
    auth: AuthSettings
    qdrant: QDrantSettings
    elasticsearch: ElasticsearchSettings
    test_db: DBTestSettings
    jwt: JWTAuthSettings
    rabbitmq: RabbitMQSettings
    redis: RedisSettings
    otp: OtpSettings
    celery: CelerySettings
    smtp: SMTPSettings
    ollama: OllamaSettings
    oauth_google: GoogleOauthSettings
    llm: LLMSettings
    stripe: StripeSettings
    order: OrderSettings = Field(default_factory=OrderSettings)

    @property
    def secure_auth_cookies(self) -> bool:
        if self.auth.secure_cookies is not None:
            return self.auth.secure_cookies
        return self.env == Environment.PROD or urlsplit(self.app.host).scheme == "https"


@lru_cache
def get_settings() -> Settings:
    env = os.getenv("FASTAPI__ENV", "dev")
    env_file_map = {
        "dev": ".env",
        "prod": ".env.prod",
        "test": ".env.test",
        "ci": ".env.ci",
    }
    env_file = BASE_DIR / env_file_map.get(env, ".env")

    return Settings(_env_file=env_file)
