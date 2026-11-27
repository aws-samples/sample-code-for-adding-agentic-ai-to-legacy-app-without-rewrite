# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""REQUEST policy: relay the caller, then make refund writes safe to repeat within one turn.

The Gateway has already validated the caller's exact Cognito access token. This module forwards that
end-user access token unchanged in Authorization to the legacy application and turns the agent's turn
ID into the refund ``Idempotency-Key`` the app requires.
"""

import base64
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from interceptor_support import http_fallback

# The agent sends its turn ID on every Gateway call of the turn. The Invoke API derives it from the
# rep's Send. It arrives here because the Gateway passes request headers through.
_TURN_ID_HEADER = "x-orderdesk-turn-id"
_TURN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_REFUND_CONTEXT_ERROR = "Refund requires a valid authenticated rep and turn ID"


class _RefundContextError(ValueError):
    """The interceptor cannot derive a replay-safe key for a refund write."""


def _find_header(headers: dict[str, Any] | None, name: str) -> str | None:
    """Return a request header's value, matched case-insensitively."""
    for key, value in (headers or {}).items():
        if isinstance(key, str) and key.lower() == name and value:
            return value
    return None


def _find_authorization(headers: dict[str, Any] | None) -> str | None:
    return _find_header(headers, "authorization")


def handle_mcp_request(mcp: dict[str, Any]) -> dict[str, Any]:
    """Relay the caller's access token and close the refund's idempotency gap.

    A refund without the authenticated rep and turn context needed for a stable key is short-circuited
    as an MCP tool error, so the target cannot perform an unprotected write. Only Authorization is
    forwarded; the turn ID stops here.
    """
    gateway_request = mcp.get("gatewayRequest", {}) or {}
    headers = gateway_request.get("headers")
    authorization = _find_authorization(headers)
    turn_id = _find_header(headers, _TURN_ID_HEADER)
    rep_subject_id = _rep_subject_from_authorization(authorization)
    request_body = gateway_request.get("body", {})
    try:
        body = _ensure_refund_idempotency_key(request_body, turn_id, rep_subject_id)
    except _RefundContextError:
        return _refund_context_failure(request_body)

    transformed: dict[str, Any] = {"body": body}
    if authorization:
        transformed["headers"] = {"Authorization": authorization}
    return {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayRequest": transformed}}


def _refund_context_failure(request_body: Any) -> dict[str, Any]:
    """Return a valid MCP tool error without calling the refund target."""
    request_id = request_body.get("id") if isinstance(request_body, dict) else None
    body = {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {"code": "invalid_refund_context", "message": _REFUND_CONTEXT_ERROR}
                    ),
                }
            ],
            "isError": True,
        },
    }
    transformed = {"statusCode": 200, "body": body}
    return {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayResponse": transformed}}


def _rep_subject_from_authorization(authorization: str | None) -> str | None:
    """Map the already-validated access token's Cognito ``sub`` to the rep subject ID.

    The Gateway's inbound authorizer has already validated this exact token before the interceptor
    runs, so this code only decodes the claim; the legacy app validates the unchanged relay again.
    """
    parts = (authorization or "").split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or parts[1].count(".") != 2:
        return None
    access_token = parts[1]
    payload = access_token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, TypeError):
        return None
    sub = claims.get("sub") if isinstance(claims, dict) else None
    return sub if isinstance(sub, str) and sub else None


def _ensure_refund_idempotency_key(
    body: Any, turn_id: str | None = None, rep_subject_id: str | None = None
) -> Any:
    """Replace a refund ``tools/call`` argument with the key derived for this rep and turn.

    The Gateway maps the argument onto the OpenAPI header. Any key already in the arguments, in any
    casing, is replaced: only the model can put one there, and a model-made key has no guarantees.
    """
    if not isinstance(body, dict):
        return body
    params = body.get("params")
    if not isinstance(params, dict):
        return body
    name = str(params.get("name", "")).lower()
    if not ("refund" in name and "post" in name):
        return body
    args = params.get("arguments")
    args = dict(args) if isinstance(args, dict) else {}
    # Drop every casing first, so the Gateway never sees two keys for one header.
    args = {
        k: v for k, v in args.items() if not (isinstance(k, str) and k.lower() == "idempotency-key")
    }
    args["Idempotency-Key"] = _refund_idempotency_key(turn_id, name, args, rep_subject_id)
    return {**body, "params": {**params, "arguments": args}}


def _refund_idempotency_key(
    turn_id: str | None,
    tool: str,
    args: dict[str, Any],
    rep_subject_id: str | None = None,
) -> str:
    """Return one stable key for the same logical refund, rep, and turn.

    "The same refund" is its order, amount, and currency—not the free-text reason, which the model may
    reword and which the app also excludes from its replay check. Missing context is an error because a
    random key would make a repeated write look new and silently remove the refund's retry protection.
    """
    if not (turn_id and _TURN_ID_RE.fullmatch(turn_id) and rep_subject_id):
        raise _RefundContextError(_REFUND_CONTEXT_ERROR)
    try:
        amount = format(Decimal(str(args.get("amount"))).normalize(), "f")
    except (InvalidOperation, ValueError):
        amount = str(args.get("amount"))
    what = f"{args.get('order_id')}|{amount}|{str(args.get('currency') or 'USD').upper()}"
    seed = f"{rep_subject_id}\n{turn_id}\n{tool}\n{what}"
    return "turn-" + hashlib.sha256(seed.encode()).hexdigest()[:40]


def handle_http_fallback(http: dict[str, Any]) -> dict[str, Any]:
    """Defensive fallback for the HTTP shape, which an OpenAPI target does not normally use."""
    return http_fallback(http, _find_authorization)
