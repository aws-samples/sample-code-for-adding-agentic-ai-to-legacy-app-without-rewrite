# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The Assist answer WebSocket's API Gateway WebSocket API handlers: `$connect` auth and connection
ownership.

Assist opens one WSS connection per signed-in tab and offers two subprotocols, ``orderdesk.v1`` and
``bearer.<access token>``. A browser cannot put an Authorization header on a WebSocket, and a token in
the URL goes wherever URLs are logged; a subprotocol travels in a header. The handshake then requires
the server to pick one of the offered protocols, which the `$connect` handler does (``orderdesk.v1``,
never the one carrying the token).

- ``authorize`` accepts the same tokens as the Assist Invoke API (API Gateway HTTP API): a Cognito
  **access token** signed by the pool, issued to this app client, and not expired. The HTTP API reaches
  that rule with its JWT authorizer plus a required access-token scope; this code checks ``token_use``
  directly. It hands the rep's ``sub`` and token expiry to the integration.
- ``handler`` on ``$connect`` records ``connectionId -> sub`` until expiry; on ``$disconnect`` it
  forgets the connection. The Assist Invoke API worker looks up a rep's connections by ``sub`` and
  pushes through its separate HTTPS WebSocket management endpoint.

Nothing arrives *from* the browser on this WSS connection: it only listens.
"""

import logging
import os

import boto3
import jwt
from jwt import PyJWKClient

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_PROTOCOL = "orderdesk.v1"
_BEARER = "bearer."

_jwks: PyJWKClient | None = None
_ddb = None


def _offered(headers: dict | None) -> list[str]:
    """The subprotocols the client offered, in order."""
    for key, value in (headers or {}).items():
        if isinstance(key, str) and key.lower() == "sec-websocket-protocol" and value:
            return [p.strip() for p in value.split(",") if p.strip()]
    return []


def _token(offered: list[str]) -> str | None:
    for protocol in offered:
        if protocol.startswith(_BEARER):
            return protocol[len(_BEARER) :]
    return None


def verify(token: str) -> dict:
    """Validate a Cognito access token for this app client and return its claims. Raises on failure."""
    global _jwks
    issuer = os.environ["COGNITO_ISSUER"]
    if _jwks is None:
        _jwks = PyJWKClient(f"{issuer}/.well-known/jwks.json")
    claims = jwt.decode(
        token,
        _jwks.get_signing_key_from_jwt(token).key,
        algorithms=["RS256"],
        issuer=issuer,
        # Access tokens carry client_id, not aud.
        options={"verify_aud": False, "require": ["exp", "iss", "sub"]},
    )
    if claims.get("token_use") != "access":
        raise jwt.InvalidTokenError("not an access token")
    if claims.get("client_id") != os.environ["COGNITO_CLIENT_ID"]:
        raise jwt.InvalidTokenError("client_id mismatch")
    return claims


def _policy(principal: str, effect: str, resource: str, context: dict | None = None) -> dict:
    out = {
        "principalId": principal,
        "policyDocument": {
            "Version": "2012-10-17",
            "Statement": [{"Action": "execute-api:Invoke", "Effect": effect, "Resource": resource}],
        },
    }
    if context:
        out["context"] = context
    return out


def authorize(event, _context):
    """$connect authorizer: allow a valid rep token offered as a subprotocol, deny anything else."""
    offered = _offered(event.get("headers"))
    token = _token(offered)
    resource = event.get("methodArn", "*")
    if not token or _PROTOCOL not in offered:
        return _policy("anonymous", "Deny", resource)
    try:
        claims = verify(token)
    except Exception as exc:  # noqa: BLE001 — any verification failure is a denial
        # Log one of two fixed categories, never the token, exception message, or other input.
        if isinstance(exc, jwt.ExpiredSignatureError):
            logger.info("socket authentication rejected: expired")
        else:
            logger.info("socket authentication rejected: invalid")
        return _policy("anonymous", "Deny", resource)
    return _policy(
        claims["sub"], "Allow", resource, {"sub": claims["sub"], "exp": int(claims["exp"])}
    )


def _table():
    global _ddb
    if _ddb is None:
        _ddb = boto3.client("dynamodb")
    return _ddb


def handler(event, _context):
    """$connect: record the connection for its rep and pick the subprotocol. $disconnect: forget it."""
    ctx = event.get("requestContext") or {}
    route = ctx.get("routeKey")
    connection_id = ctx.get("connectionId") or ""
    table = os.environ["CONNECTIONS_TABLE"]

    if route == "$connect":
        auth = ctx.get("authorizer") or {}
        sub, exp = auth.get("sub"), auth.get("exp")
        if not sub or not exp or not connection_id:
            return {"statusCode": 403}
        _table().put_item(
            TableName=table,
            Item={
                "connectionId": {"S": connection_id},
                "sub": {"S": str(sub)},
                # The connection is worth pushing to only while the token it opened with is valid.
                "expiresAt": {"N": str(int(exp))},
            },
        )
        return {"statusCode": 200, "headers": {"Sec-WebSocket-Protocol": _PROTOCOL}}

    if route == "$disconnect":
        if connection_id:
            _table().delete_item(TableName=table, Key={"connectionId": {"S": connection_id}})
        return {"statusCode": 200}

    return {"statusCode": 400}
