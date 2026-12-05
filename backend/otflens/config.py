"""Application configuration. Everything comes from environment variables (prefix OTFLENS_)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DATA_DIR = Path(__file__).parent / "data"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OTFLENS_", env_file=".env", extra="ignore")

    env: str = "development"  # development | production | test
    database_url: str = "sqlite:///./otflens.db"
    redis_url: str | None = None
    jobs_mode: str = "inline"  # inline (thread pool) | celery
    celery_broker_url: str | None = None

    # security
    secret_key: str = Field(default="", description="JWT signing + secret encryption key seed")
    session_ttl_minutes: int = 480
    cookie_secure: bool = False
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:8080"]
    bootstrap_admin_user: str = "admin"
    bootstrap_admin_password: str | None = None
    auth_mode: str = "local"  # local | oidc | ldap  (local always remains available when enabled)
    allow_local_auth: bool = True
    rate_limit_per_minute: int = 600
    login_rate_limit_per_minute: int = 20
    login_lock_after: int = 5  # failed sign-ins before an account is locked
    login_lock_minutes: int = 15

    # outbound / SSRF
    allow_private_endpoints: bool = False
    endpoint_allowlist: list[str] = []  # hostnames explicitly allowed even if private (e.g. minio)
    local_storage_roots: list[str] = []  # directories readable through the local storage plugin
    secret_files_dir: str | None = None  # root for local:// secret refs
    # whether non-admin users may put env:// / local:// references (server-side values) in connections; disable on shared/public hosts
    allow_server_secret_refs: bool = True

    # demo
    demo_mode: bool = False
    demo_warehouse: str = "./demo-warehouse"
    demo_s3_endpoint: str | None = None
    demo_s3_bucket: str = "warehouse"
    demo_s3_access_key: str | None = None
    demo_s3_secret_key: str | None = None

    # limits (defaults - administrators can override at runtime in the DB)
    max_row_preview: int = 500
    max_download_bytes: int = 256 * 1024 * 1024
    query_timeout_seconds: int = 60
    cache_ttl_seconds: int = 300
    worker_concurrency: int = 8
    manifest_read_concurrency: int = 8
    max_page_size: int = 1000
    default_page_size: int = 100
    audit_retention_days: int = 365
    max_parquet_footer_bytes: int = 64 * 1024 * 1024

    # OIDC
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_redirect_uri: str | None = None
    oidc_role_claim: str = "roles"
    # LDAP
    ldap_server: str | None = None
    ldap_user_dn_template: str | None = None  # e.g. uid={username},ou=people,dc=example,dc=com
    ldap_use_ssl: bool = True
    ldap_group_role_map: dict[str, str] = {}

    # observability
    otel_endpoint: str | None = None
    log_level: str = "INFO"
    metrics_enabled: bool = True

    compat_rules_path: str | None = None  # admin-supplied override of the Teradata rules file

    # built web UI (frontend/dist) served by the API itself, for single-container hosting
    frontend_dist: str | None = None

    # optional assistant language model. provider: "bedrock" (AWS Bedrock Converse API) or "openai" (any OpenAI-compatible endpoint).
    # Unset model = rule-based assistant only.
    llm_provider: str = "openai"
    llm_model: str | None = None  # Bedrock model / inference-profile id, or the OpenAI-compatible model name
    llm_endpoint: str | None = None  # OpenAI-compatible base URL (provider=openai)
    llm_api_key_ref: str | None = None  # env:// | secret:// | local:// reference (provider=openai)
    llm_region: str | None = None  # provider=bedrock; default: AWS_REGION / AWS_DEFAULT_REGION / us-east-1
    llm_aws_profile: str | None = None
    llm_access_key_id_ref: str | None = None  # optional static AWS credentials for Bedrock (else the standard AWS credential chain)
    llm_secret_access_key_ref: str | None = None
    llm_session_token_ref: str | None = None
    llm_timeout_seconds: int = 60
    llm_max_tokens: int = 1200
    llm_max_steps: int = 6  # tool-calling rounds per question
    llm_max_tool_chars: int = 7000

    @field_validator("database_url")
    @classmethod
    def _psycopg_driver(cls, v: str) -> str:
        # Hosted Postgres providers hand out postgres:// or postgresql:// URLs; only the psycopg 3 driver is installed.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix):]
        return v

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def effective_local_roots(self) -> list[str]:
        roots = list(self.local_storage_roots)
        if self.demo_mode and not self.demo_s3_endpoint:
            roots.append(str(Path(self.demo_warehouse).resolve()))
        return roots


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
