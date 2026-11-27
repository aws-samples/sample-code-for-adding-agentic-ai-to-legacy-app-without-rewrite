# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""RESPONSE policy: narrow customer contact data, then report whether the policy matched.

The response remains complete even when nothing matched: for an MCP target, an empty interceptor output
does not mean pass-through. Redaction is deliberately fail-open, with an EMF count as its signal.
"""

import json
import time
from typing import Any

from interceptor_support import redact_mcp_result

# Removed from a customer record before it reaches the model. Matched on the lower-cased field name,
# so `Email` still hits and `emailAddress` does not: that is a denylist's defining weakness.
_CONTACT_FIELDS = frozenset({"email", "phone", "street_address", "streetaddress"})

# Left in place of a redacted value, so the model knows a value exists and is withheld.
_REDACTED = "[redacted]"


def handle_mcp_response(mcp: dict[str, Any]) -> dict[str, Any]:
    """Narrow the app's response before the caller and model see it.

    Always return the complete response, body AND status code. On an MCP target the return value *is*
    the response: an empty object answers ``200 {}``, and a missing ``statusCode`` fails the call.
    """
    gateway_response = mcp.get("gatewayResponse") or {}
    body, redacted = redact_mcp_result(gateway_response.get("body"), _redact_customer_contact)
    _emit_redaction_metric(redacted)
    status = gateway_response.get("statusCode")
    transformed: dict[str, Any] = {
        "body": body,
        # Never omit, never null — see the docstring.
        "statusCode": 200 if status is None else status,
    }
    return {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayResponse": transformed}}


def _redact_customer_contact(value: Any) -> tuple[Any, int]:
    """Replace contact fields inside any ``customer`` object; return the result and count.

    Walks dicts and lists, so it finds the customer record wherever an endpoint nests it. Only values
    reached through a ``customer`` key are touched.
    """
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        redacted = 0
        for key, item in value.items():
            if isinstance(key, str) and key.lower() == "customer" and isinstance(item, dict):
                scrubbed = {}
                for field, field_value in item.items():
                    if (
                        isinstance(field, str)
                        and field.lower() in _CONTACT_FIELDS
                        and field_value is not None
                    ):
                        scrubbed[field] = _REDACTED
                        redacted += 1
                    else:
                        scrubbed[field] = field_value
                out[key] = scrubbed
            else:
                new_item, count = _redact_customer_contact(item)
                out[key] = new_item
                redacted += count
        return out, redacted
    if isinstance(value, list):
        results = [_redact_customer_contact(item) for item in value]
        return [item for item, _ in results], sum(count for _, count in results)
    return value, 0


def _emit_redaction_metric(redacted: int) -> None:
    """Publish the number of fields removed as a CloudWatch embedded metric.

    The redaction fails open, so alarm on this count reaching zero while traffic continues. The metric
    contains only the count, never anything from the payload, and adds no API call or IAM permission.
    """
    print(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": "OrderDesk/Interceptor",
                            "Dimensions": [[]],
                            "Metrics": [{"Name": "ContactFieldsRedacted", "Unit": "Count"}],
                        }
                    ],
                },
                "ContactFieldsRedacted": redacted,
            }
        )
    )
