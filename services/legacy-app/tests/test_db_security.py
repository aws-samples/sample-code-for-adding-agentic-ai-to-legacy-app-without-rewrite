# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
from types import SimpleNamespace

from app import db
from app.config import Settings


def test_rds_trust_bundle_is_present_and_parseable():
    settings = Settings()
    bundle = settings.db_ssl_root_cert
    with open(bundle, encoding="utf-8") as certs:
        pem = certs.read()
    assert pem.count("-----BEGIN CERTIFICATE-----") > 0
    assert pem.count("-----BEGIN CERTIFICATE-----") == pem.count("-----END CERTIFICATE-----")


def test_postgresql_engine_requires_hostname_verified_tls(monkeypatch):
    captured = {}

    def fake_create_engine(url, **kwargs):
        captured.update(url=url, **kwargs)
        return object()

    monkeypatch.setattr(
        db,
        "get_settings",
        lambda: SimpleNamespace(
            sqlalchemy_url="postgresql+psycopg://user:password@db.example/orderdesk",
            db_ssl_root_cert="/app/certs/global-bundle.pem",
        ),
    )
    monkeypatch.setattr(db, "create_engine", fake_create_engine)
    previous_engine = db._engine  # noqa: SLF001 - preserve the session-scoped SQLite fixture
    previous_factory = db._session_factory  # noqa: SLF001
    db.reset_engine_for_tests()
    try:
        db.get_engine()
    finally:
        db._engine = previous_engine  # noqa: SLF001
        db._session_factory = previous_factory  # noqa: SLF001

    assert captured["pool_pre_ping"] is True
    assert captured["connect_args"] == {
        "sslmode": "verify-full",
        "sslrootcert": "/app/certs/global-bundle.pem",
    }
