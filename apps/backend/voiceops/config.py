"""Runtime configuration, loaded from environment variables.

Secrets are only ever read from the environment (or files mounted by the
orchestrator, e.g. ECS injecting Secrets Manager values as env vars).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

# Well-known development values. Production startup refuses them.
DEV_ADMIN_TOKEN = "local-dev-admin-token-change-me"  # noqa: S105 - refused in production
DEV_SYNTHETIC_SECRET = "local-dev-synthetic-webhook-secret"  # noqa: S105 - refused in production


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    app_env: Literal["local", "test", "staging", "production"] = "local"
    service_name: str = "voiceops"
    log_level: str = "INFO"

    # --- Database ---
    database_url: str = "postgresql+psycopg://voiceops:voiceops@localhost:5432/voiceops"
    # Optional: injected separately (e.g. an RDS-managed secret) and set on the URL, so the
    # password never has to be embedded in, or percent-encoded into, DATABASE_URL.
    database_password: SecretStr | None = None
    # Optional: a Secrets Manager secret (JSON with a "password" key, e.g. the RDS-managed
    # master secret) read at connection time, so rotation needs no restart.
    database_password_secret_arn: str | None = None
    db_pool_size: int = 10
    db_statement_timeout_ms: int = 15_000

    # --- Queue (SQS / ElasticMQ) ---
    aws_region: str = "us-east-1"
    sqs_endpoint_url: str | None = None  # set for ElasticMQ/LocalStack; unset on AWS
    sqs_events_queue_name: str = "voiceops-events"
    sqs_dlq_name: str = "voiceops-events-dlq"
    sqs_events_queue_url: str | None = None  # optional explicit URLs (Terraform outputs)
    sqs_dlq_url: str | None = None
    sqs_create_queues: bool = False  # local/test convenience only
    sqs_send_timeout_seconds: float = 2.0  # per attempt, gateway sends only
    sqs_max_send_attempts: int = 2  # keeps a failing send under ~7 s, inside provider deadlines

    # --- Webhooks / provider adapters ---
    # Adapters are pluggable and opt-in. Core functionality never depends on a commercial provider.
    enabled_providers: str = "synthetic,generic"
    max_webhook_body_bytes: int = 256 * 1024
    webhook_signature_tolerance_seconds: int = 300
    generic_webhook_secret: SecretStr | None = None  # voiceops.event/v1 senders (custom/self-hosted agents)
    synthetic_webhook_secret: SecretStr = SecretStr(DEV_SYNTHETIC_SECRET)
    retell_api_key: SecretStr | None = None  # optional Retell adapter: the API key with the webhook badge
    retell_allowed_ips: str = ""  # optional comma-separated source IP allowlist

    # --- API security ---
    admin_api_token: SecretStr = SecretStr(DEV_ADMIN_TOKEN)
    read_api_token: SecretStr | None = None  # when set, read endpoints require it (or admin)
    cors_allow_origins: str = "http://localhost:3000"
    trust_forwarded_for: bool = False

    # --- Simulation lab ---
    simulation_enabled: bool | None = None  # None => enabled only outside production
    simulation_target_url: str = "http://localhost:8000"
    simulation_max_calls: int = 2_000

    # --- Worker ---
    worker_concurrency: int = 8
    worker_max_attempts: int = 5
    worker_backoff_base_seconds: float = 2.0
    worker_backoff_cap_seconds: float = 120.0
    worker_backoff_min_seconds: int = 1
    worker_visibility_timeout_seconds: int = 60
    worker_wait_time_seconds: int = 10
    worker_metrics_port: int = 9101
    worker_circuit_breaker_threshold: int = 5
    worker_circuit_breaker_pause_seconds: float = 15.0
    worker_circuit_breaker_max_pause_seconds: float = 60.0
    worker_shutdown_grace_seconds: float = 25.0
    worker_heartbeat_seconds: float = 10.0

    # --- Incidents / notifications ---
    evaluator_enabled: bool = True
    evaluator_interval_seconds: float = 30.0
    slack_webhook_url: SecretStr | None = None
    console_notifications_enabled: bool = True

    # --- Retention ---
    event_retention_days: int = 30
    attempt_retention_days: int = 30

    # --- Tracing ---
    otel_exporter_otlp_endpoint: str | None = None

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def simulation_allowed(self) -> bool:
        if self.simulation_enabled is None:
            return not self.is_production
        return self.simulation_enabled

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_allow_origins.split(",") if o.strip()]

    @property
    def provider_names(self) -> set[str]:
        return {p.strip().lower() for p in self.enabled_providers.split(",") if p.strip()}

    @property
    def sqlalchemy_url(self) -> str:
        if self.database_password is None:
            return self.database_url
        url = make_url(self.database_url).set(password=self.database_password.get_secret_value())
        return url.render_as_string(hide_password=False)

    @property
    def retell_ip_allowlist(self) -> set[str]:
        return {ip.strip() for ip in self.retell_allowed_ips.split(",") if ip.strip()}

    @model_validator(mode="after")
    def _production_guards(self) -> Settings:
        if self.is_production:
            token = self.admin_api_token.get_secret_value()
            if token == DEV_ADMIN_TOKEN or len(token) < 32:
                raise ValueError("ADMIN_API_TOKEN must be set to a random value of >= 32 chars in production")
            if "synthetic" in self.provider_names and (
                self.synthetic_webhook_secret.get_secret_value() == DEV_SYNTHETIC_SECRET
            ):
                raise ValueError(
                    "SYNTHETIC_WEBHOOK_SECRET must be changed "
                    "(or synthetic removed from ENABLED_PROVIDERS) in production"
                )
            if "*" in self.cors_origins:
                raise ValueError("Wildcard CORS origins are not allowed in production")
            read = self.read_api_token.get_secret_value() if self.read_api_token else ""
            if len(read) < 32:
                raise ValueError("READ_API_TOKEN must be set to a random value of >= 32 chars in production")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()


def default_max_receive_count(settings: Settings) -> int:
    """SQS redrive maxReceiveCount should exceed the worker's own attempt limit so
    the worker (which attaches error metadata) normally dead-letters first."""
    return settings.worker_max_attempts + 3


__all__ = ["Field", "Settings", "get_settings", "reset_settings_cache"]
