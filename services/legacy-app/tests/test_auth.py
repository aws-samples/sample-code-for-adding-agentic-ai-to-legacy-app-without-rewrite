# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for Cognito access-token verification (locally-signed RS256 tokens)."""

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app import auth
from app.config import get_settings

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PRIV = _key.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
)
_PUB = _key.public_key().public_bytes(
    serialization.Encoding.PEM,
    serialization.PublicFormat.SubjectPublicKeyInfo,
)


@pytest.fixture(autouse=True)
def _patch_signing_key(monkeypatch):
    monkeypatch.setattr(auth, "_get_signing_key", lambda token, settings: _PUB)


def _token(**overrides) -> str:
    settings = get_settings()
    claims = {
        "iss": settings.cognito_issuer,
        "client_id": settings.cognito_client_id,
        "token_use": "access",
        "cognito:username": "mary_major@example.com",
        "cognito:groups": ["refund"],
        "scope": "openid email",
        "exp": datetime.now(UTC) + timedelta(minutes=10),
    }
    claims.update(overrides)
    return jwt.encode(claims, _PRIV, algorithm="RS256")


def test_valid_access_token_yields_principal():
    claims = auth.verify_token(_token(), get_settings())
    principal = auth.principal_from_claims(claims)
    assert principal.username == "mary_major@example.com"
    assert principal.in_group("refund")
    assert "openid" in principal.scopes


def test_expired_token_rejected():
    stale = _token(exp=datetime.now(UTC) - timedelta(minutes=1))
    with pytest.raises(jwt.ExpiredSignatureError):
        auth.verify_token(stale, get_settings())


def test_wrong_issuer_rejected():
    with pytest.raises(jwt.InvalidIssuerError):
        auth.verify_token(_token(iss="https://evil.example"), get_settings())


def test_id_token_rejected_only_access_allowed():
    with pytest.raises(jwt.InvalidTokenError):
        # "id" is the public token_use claim discriminator, not a credential.
        auth.verify_token(_token(token_use="id"), get_settings())  # noqa: S106  # nosec B106


def test_wrong_client_id_rejected():
    with pytest.raises(jwt.InvalidTokenError):
        auth.verify_token(_token(client_id="someone-else"), get_settings())


def test_tampered_signature_rejected(monkeypatch):
    # Sign with a DIFFERENT key; verification against the real public key must fail.
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_priv = other.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    settings = get_settings()
    forged = jwt.encode(
        {
            "iss": settings.cognito_issuer,
            "client_id": settings.cognito_client_id,
            "token_use": "access",
            "exp": datetime.now(UTC) + timedelta(minutes=10),
        },
        other_priv,
        algorithm="RS256",
    )
    with pytest.raises(jwt.InvalidSignatureError):
        auth.verify_token(forged, settings)
