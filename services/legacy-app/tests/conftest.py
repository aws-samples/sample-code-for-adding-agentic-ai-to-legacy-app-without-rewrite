# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Shared pytest fixtures. Forces SQLite + test auth config before app modules load."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("COGNITO_ISSUER", "https://issuer.test/pool")
os.environ.setdefault("COGNITO_CLIENT_ID", "test-client")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import seed as seed_module  # noqa: E402
from app.auth import Principal, get_current_principal  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import reset_engine_for_tests  # noqa: E402
from app.main import app  # noqa: E402
from app.migrate import run_migrations  # noqa: E402

# Canonical demo ids come from the seed module — tests and deploy share one source of truth.
TEST_CUSTOMER_ID = seed_module.DEMO_CUSTOMER_ID
TEST_ORDER_ID = seed_module.DEMO_ORDER_ID


@pytest.fixture(scope="session", autouse=True)
def _prepare_database():
    get_settings.cache_clear()
    reset_engine_for_tests()
    run_migrations()
    yield


@pytest.fixture(scope="session", autouse=True)
def _seed(_prepare_database):
    """Seed the canonical demo dataset once for read-endpoint tests."""
    seed_module.seed()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _override(principal: Principal):
    app.dependency_overrides[get_current_principal] = lambda: principal


@pytest.fixture
def as_mary():
    """Mary, with the refund group.

    ⚠️ `username` here is an email for readability, which is NOT what a real token carries. The
    deployed pool uses `signInAliases: { email: true }`, so Cognito's username is a generated UUID
    and a minted access token has `username = 68819350-6081-...` and no `email` claim. Yielded so
    tests can assert against this value rather than hardcoding a string that looks like wire truth
    and isn't.
    """
    principal = Principal(
        username="mary_major@example.com", email="mary_major@example.com", groups=["refund"]
    )
    _override(principal)
    yield principal
    app.dependency_overrides.pop(get_current_principal, None)


@pytest.fixture
def as_john():
    _override(
        Principal(
            username="john_stiles@example.com",
            email="john_stiles@example.com",
            groups=["standard"],
        )
    )
    yield
    app.dependency_overrides.pop(get_current_principal, None)


@pytest.fixture
def as_nobody():
    """A valid token for someone in the pool without configured support-group read access."""
    _override(Principal(username="auditor@example.com", email="auditor@example.com", groups=[]))
    yield
    app.dependency_overrides.pop(get_current_principal, None)
