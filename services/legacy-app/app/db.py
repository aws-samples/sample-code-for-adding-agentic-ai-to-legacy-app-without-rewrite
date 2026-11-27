# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Database engine and session management."""

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None  # pylint: disable=unsubscriptable-object


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        settings = get_settings()
        url = settings.sqlalchemy_url
        if url.startswith("sqlite"):
            # StaticPool keeps a single in-memory connection alive across sessions (tests).
            _engine = create_engine(
                url, connect_args={"check_same_thread": False}, poolclass=StaticPool
            )
        else:
            # Aurora rejects plaintext connections, and verify-full validates both its RDS CA chain
            # and the endpoint hostname. A missing or stale bundle fails closed at connection time.
            _engine = create_engine(
                url,
                pool_pre_ping=True,
                connect_args={
                    "sslmode": "verify-full",
                    "sslrootcert": settings.db_ssl_root_cert,
                },
            )
    return _engine


def get_session_factory() -> sessionmaker[Session]:  # pylint: disable=unsubscriptable-object
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)
    return _session_factory


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a scoped session."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def reset_engine_for_tests() -> None:
    """Test helper: drop the cached engine and session (conftest calls it once per test session)."""
    global _engine, _session_factory
    _engine = None
    _session_factory = None
