# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Protocol plumbing shared by the request and response interceptor policies.

This module knows the MCP text/structured-content shapes, the defensive HTTP fallback, and the
structure-only diagnostic. It contains no OrderDesk policy and is not opened in the talk.
"""

import json
from collections.abc import Callable
from typing import Any

# (value) -> (rewritten value, how many fields were redacted)
Redactor = Callable[[Any], tuple[Any, int]]


def redact_text_block(text: str, redact: Redactor) -> tuple[str, int]:
    """Apply ``redact`` inside a JSON document carried as a string.

    The Gateway serialises an OpenAPI target's JSON response body into an MCP text content block, so
    the payload to narrow is a *string* holding JSON rather than a nested object. Anything that is not
    JSON — a plain-text error from the target, say — is returned untouched rather than mangled.
    """
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return text, 0
    if not isinstance(parsed, dict | list):
        return text, 0
    redacted_value, count = redact(parsed)
    if count == 0:
        return text, 0
    return json.dumps(redacted_value), count


def redact_mcp_result(body: Any, redact: Redactor) -> tuple[Any, int]:
    """Apply ``redact`` to the ``result`` of an MCP ``tools/call`` response.

    Handles both shapes a tool result can arrive in: ``content`` text blocks (what an OpenAPI target
    produces) and ``structuredContent`` (already-parsed JSON). A ``tools/list`` response, an error
    response, or anything else unrecognised falls through unchanged — this function must never be the
    reason a response fails to reach the caller.
    """
    if not isinstance(body, dict):
        return body, 0
    result = body.get("result")
    if not isinstance(result, dict):
        return body, 0

    new_result = dict(result)
    total = 0

    content = result.get("content")
    if isinstance(content, list):
        new_content = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    new_text, count = redact_text_block(text, redact)
                    total += count
                    new_content.append({**block, "text": new_text} if count else block)
                    continue
            new_content.append(block)
        if total:
            new_result["content"] = new_content

    structured = result.get("structuredContent")
    if isinstance(structured, dict | list):
        new_structured, count = redact(structured)
        if count:
            new_result["structuredContent"] = new_structured
            total += count

    if total == 0:
        return body, 0
    return {**body, "result": new_result}, total


def http_fallback(
    http: dict[str, Any], find_authorization: Callable[[Any], str | None]
) -> dict[str, Any]:
    """Defensive fallback if the Gateway ever presents the HTTP interceptor shape.

    OpenAPI targets use the ``mcp`` shape, so this branch is not expected in normal operation; it is
    here so the interceptor degrades safely rather than erroring if the payload shape changes. HTTP
    bodies are base64-encoded strings rather than parsed JSON, so no redaction is attempted — the
    response is passed through as the docs prescribe for an unchanged HTTP-target result.
    """
    if isinstance(http.get("gatewayResponse"), dict):
        return {"interceptorOutputVersion": "1.0", "http": {}}
    gateway_request = http.get("gatewayRequest", {}) or {}
    auth = find_authorization(gateway_request.get("headers"))
    transformed: dict[str, Any] = {"body": gateway_request.get("body", "")}
    if auth:
        transformed["headers"] = {"Authorization": auth}
    return {"interceptorOutputVersion": "1.0", "http": {"transformedGatewayRequest": transformed}}


def log_shape(event: dict[str, Any]) -> None:
    """Log the *structure* of an interceptor payload — never its values.

    The payload cannot simply be logged: it carries the caller's bearer token and the customer PII the
    interceptor exists to remove. So this prints key names, the status code and the interception point
    only. It is kept because it is the only thing that makes the two invocations *visible*; both
    failure modes the README describes presented as a plausible-looking success with no error anywhere.

    ``print`` rather than ``logging`` on purpose: under this function's configuration a module-level
    logger emitted nothing, and a diagnostic that silently emits nothing is worse than none.
    """
    response = (event.get("mcp") or {}).get("gatewayResponse")
    is_response = isinstance(response, dict)
    body = response.get("body") if is_response else None
    point = "RESPONSE" if is_response else "REQUEST"
    status = response.get("statusCode") if is_response else None
    keys = sorted(body.keys()) if isinstance(body, dict) else None
    print(f"interception point={point} status={status!r} body_keys={keys}")
