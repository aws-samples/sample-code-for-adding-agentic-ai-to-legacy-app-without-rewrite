# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Runtime configuration for the OrderDesk legacy application.

Values come from environment variables. In AWS, the ECS task injects DB_* from the RDS
Secrets Manager secret and the Cognito settings from stack outputs. Locally / in tests,
DATABASE_URL can point at SQLite.
"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", extra="ignore", case_sensitive=False)

    # --- Database ---
    database_url: str | None = None
    db_host: str | None = None
    db_port: int = 5432
    db_user: str | None = None
    db_password: str | None = None
    db_name: str = "orderdesk"
    # AWS publishes this bundle for certificate and hostname verification of RDS/Aurora endpoints.
    db_ssl_root_cert: str = str(Path(__file__).resolve().parents[1] / "certs/global-bundle.pem")

    # --- Auth ---
    cognito_issuer: str | None = None
    cognito_client_id: str | None = None
    cognito_region: str = "us-west-2"
    refund_group: str = "refund"
    # Membership in either configured support group grants read access to orders, shipments, and
    # tickets. This is group-level access, not record ownership.
    support_groups: str = "refund,standard"

    # --- App metadata ---
    app_title: str = "OrderDesk API"
    app_version: str = "1.0.0"

    # Safety: the implicit in-memory SQLite fallback must be opted into, so a misconfigured
    # production task (missing DB_*) fails loudly instead of silently starting on an empty DB.
    allow_sqlite_fallback: bool = False

    @property
    def sqlalchemy_url(self) -> str:
        """Resolve the SQLAlchemy URL from explicit URL, DB_* parts, or guarded sqlite fallback."""
        if self.database_url:
            return self.database_url
        if self.db_host and self.db_user and self.db_password:
            return (
                f"postgresql+psycopg://{self.db_user}:{self.db_password}"
                f"@{self.db_host}:{self.db_port}/{self.db_name}"
            )
        if self.allow_sqlite_fallback:
            return "sqlite+pysqlite:///:memory:"
        raise RuntimeError(
            "No database configured. Set DATABASE_URL, or DB_HOST/DB_USER/DB_PASSWORD, "
            "or ALLOW_SQLITE_FALLBACK=1 for local development."
        )

    @property
    def support_group_list(self) -> list[str]:
        return [g.strip() for g in self.support_groups.split(",") if g.strip()]

    @property
    def is_sqlite(self) -> bool:
        return self.sqlalchemy_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    return Settings()
