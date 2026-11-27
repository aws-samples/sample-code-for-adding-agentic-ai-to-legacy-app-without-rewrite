# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Cognito JWT validation and authorization dependencies.

Every protected endpoint depends on ``get_current_principal``, which validates a Cognito-issued
**access token** (signature via JWKS, issuer, expiry, ``token_use=access``, and the configured
client id) and extracts the ``cognito:groups`` claim. Authorization is a group check, because group
membership is the reliable per-user signal: reads need configured support-group access
(``require_support_rep``), while the refund capability requires the Cognito ``refund`` group
(``require_refund``). The modeled ``orders/refund`` OAuth scope is not used for per-user
authorization.
The agent is NEVER the security boundary — this runs server-side on every request.
"""

from dataclasses import dataclass, field

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient

from .config import Settings, get_settings

_bearer = HTTPBearer(auto_error=False)
_jwks_client: PyJWKClient | None = None


@dataclass
class Principal:
    username: str
    email: str | None
    groups: list[str] = field(default_factory=list)
    scopes: list[str] = field(default_factory=list)

    def in_group(self, group: str) -> bool:
        return group in self.groups


def _get_signing_key(token: str, settings: Settings):
    """Resolve the RSA signing key for a token from the pool's JWKS. Patched in unit tests."""
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = PyJWKClient(f"{settings.cognito_issuer}/.well-known/jwks.json")
    return _jwks_client.get_signing_key_from_jwt(token).key


def verify_token(token: str, settings: Settings) -> dict:
    """Validate a Cognito access token and return its claims. Raises jwt exceptions on failure."""
    signing_key = _get_signing_key(token, settings)
    claims = jwt.decode(
        token,
        signing_key,
        algorithms=["RS256"],
        issuer=settings.cognito_issuer,
        options={"verify_aud": False, "require": ["exp", "iss"]},
    )
    # Access tokens carry token_use=access and client_id (not aud).
    if claims.get("token_use") != "access":
        raise jwt.InvalidTokenError("not an access token")
    if settings.cognito_client_id and claims.get("client_id") != settings.cognito_client_id:
        raise jwt.InvalidTokenError("client_id mismatch")
    return claims


def principal_from_claims(claims: dict) -> Principal:
    scope_raw = claims.get("scope", "")
    return Principal(
        username=claims.get("username") or claims.get("cognito:username") or claims.get("sub", ""),
        email=claims.get("email"),
        groups=list(claims.get("cognito:groups", []) or []),
        scopes=scope_raw.split() if isinstance(scope_raw, str) else [],
    )


def get_current_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    settings: Settings = Depends(get_settings),
) -> Principal:
    if not settings.cognito_issuer or not settings.cognito_client_id:
        # Misconfiguration — fail closed rather than accept unverified/broadly-scoped tokens.
        raise HTTPException(
            status_code=500, detail={"code": "auth_misconfigured", "message": "Auth not configured"}
        )
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=401, detail={"code": "unauthorized", "message": "Missing bearer token"}
        )
    try:
        claims = verify_token(credentials.credentials, settings)
    except Exception as exc:  # noqa: BLE001 — any verification failure is a 401
        raise HTTPException(
            status_code=401, detail={"code": "unauthorized", "message": "Invalid token"}
        ) from exc
    return principal_from_claims(claims)


def require_refund(
    principal: "Principal" = Depends(get_current_principal),
    settings: Settings = Depends(get_settings),
) -> "Principal":
    """Authorize the refund capability via Cognito group membership (server-side)."""
    if not principal.in_group(settings.refund_group):
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "Requires refund capability"},
        )
    return principal


def require_support_rep(
    principal: "Principal" = Depends(get_current_principal),
    settings: Settings = Depends(get_settings),
) -> "Principal":
    """Authorize a read through configured support-group membership (server-side)."""
    if not any(principal.in_group(group) for group in settings.support_group_list):
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "Requires support rep role"},
        )
    return principal
