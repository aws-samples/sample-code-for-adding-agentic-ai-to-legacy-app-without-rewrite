# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""AgentCore Gateway interceptor router: one Lambda, request and response policy kept separate.

The same handler is registered on both interception points. Route on the *value* of
``gatewayResponse``: observed REQUEST payloads include that key with a null value.
"""

from typing import Any

from interceptor_support import log_shape
from request_interceptor import handle_http_fallback, handle_mcp_request
from response_interceptor import handle_mcp_response


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Route one Gateway interception event without logging any payload value."""
    # Never log `event` — it carries the caller's bearer token when passRequestHeaders=true, and on
    # the response path it carries the customer PII the response policy exists to remove.
    if isinstance(event, dict):
        log_shape(event)

    if isinstance(event, dict) and "mcp" in event:
        mcp = event["mcp"] or {}
        # Test the VALUE, never the key's presence: on a REQUEST the key is present and null.
        if isinstance(mcp.get("gatewayResponse"), dict):
            return handle_mcp_response(mcp)
        return handle_mcp_request(mcp)

    if isinstance(event, dict) and "http" in event:
        return handle_http_fallback(event["http"] or {})

    # Unknown shape: relay nothing, so no Authorization reaches the app and it answers its own 401.
    return {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayRequest": {}}}
