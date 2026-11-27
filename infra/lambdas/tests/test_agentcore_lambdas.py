# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for the Gateway interceptor's REQUEST path, as the live e2e exercised it: the token relay
(fail-closed when absent) and the refund Idempotency-Key. (The OpenAPI normalizer's tests live next to
it, in scripts/tests/.)

Run with the infra venv:  .venv-infra/bin/python -m pytest infra/lambdas -q
"""

import importlib.util
import os
import sys

_HERE = os.path.dirname(__file__)


def _load(module_name: str, rel_path: str):
    path = os.path.join(_HERE, "..", rel_path)
    # Each asset directory's sibling modules are imported top-level, as the Lambda runtime does.
    asset_dir = os.path.dirname(os.path.abspath(path))
    if asset_dir not in sys.path:
        sys.path.insert(0, asset_dir)
    spec = importlib.util.spec_from_file_location(module_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


interceptor = _load("agentcore_interceptor_index", "runtime/agentcore_interceptor/index.py")

_REFUND_AUTHORIZATION = "Bearer e30.eyJzdWIiOiJyZXAtMTIzNDU2NzgifQ.e30"
_REFUND_TURN_ID = "turn-1111aaaa"

# --- interceptor: token relay -------------------------------------------------------------------


def test_mcp_forwards_authorization_case_insensitive():
    event = {
        "mcp": {
            "gatewayRequest": {
                "headers": {"authorization": "Bearer abc"},
                "body": {"jsonrpc": "2.0", "id": 1},
            }
        }
    }
    out = interceptor.lambda_handler(event, None)
    t = out["mcp"]["transformedGatewayRequest"]
    assert t["headers"]["Authorization"] == "Bearer abc"
    assert t["body"] == {"jsonrpc": "2.0", "id": 1}  # body echoed unchanged
    assert out["interceptorOutputVersion"] == "1.0"


def test_mcp_fails_closed_without_header():
    # passRequestHeaders off / no headers -> no Authorization forwarded (legacy application will 401).
    event = {"mcp": {"gatewayRequest": {"body": {"m": 1}}}}
    out = interceptor.lambda_handler(event, None)
    t = out["mcp"]["transformedGatewayRequest"]
    assert "headers" not in t
    assert t["body"] == {"m": 1}


def test_mcp_blank_authorization_not_forwarded():
    event = {"mcp": {"gatewayRequest": {"headers": {"Authorization": ""}, "body": {}}}}
    out = interceptor.lambda_handler(event, None)
    assert "headers" not in out["mcp"]["transformedGatewayRequest"]


def test_unknown_shape_is_noop():
    out = interceptor.lambda_handler({"something": "else"}, None)
    assert out["mcp"]["transformedGatewayRequest"] == {}


def test_http_shape_fallback_forwards_authorization():
    event = {"http": {"gatewayRequest": {"headers": {"Authorization": "Bearer z"}, "body": "b64"}}}
    out = interceptor.lambda_handler(event, None)
    t = out["http"]["transformedGatewayRequest"]
    assert t["headers"]["Authorization"] == "Bearer z"
    assert t["body"] == "b64"


# --- interceptor: Idempotency-Key injection for refunds -----------------------------------------
# The interceptor's gatewayRequest.body is the INBOUND MCP JSON-RPC envelope: the tool call is in
# body.params (name + arguments). The refund tool argument set often omits the optional
# Idempotency-Key, so the interceptor injects one into the arguments (the Gateway maps it to the
# outbound header).


def _refund_call(arguments):
    return {
        "mcp": {
            "gatewayRequest": {
                "headers": {
                    "Authorization": _REFUND_AUTHORIZATION,
                    "X-OrderDesk-Turn-Id": _REFUND_TURN_ID,
                },
                "httpMethod": "POST",
                "path": "/mcp",
                "body": {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "orderdesk-api-target___post_orders_refunds",
                        "arguments": arguments,
                    },
                },
            }
        }
    }


def test_mcp_injects_idempotency_key_into_refund_arguments_when_absent():
    event = _refund_call(
        {"order_id": 10473, "amount": 12.0, "currency": "USD", "reason": "shipping"}
    )
    out = interceptor.lambda_handler(event, None)
    t = out["mcp"]["transformedGatewayRequest"]
    assert t["headers"]["Authorization"] == _REFUND_AUTHORIZATION
    args = t["body"]["params"]["arguments"]
    assert args["Idempotency-Key"]  # injected
    assert len(args["Idempotency-Key"]) >= 16
    # Existing arguments preserved.
    assert args["order_id"] == 10473 and args["amount"] == 12.0


def test_mcp_replaces_a_model_supplied_idempotency_key():
    # Through the Gateway, only the model can put a key in the arguments; the handler mints its own.
    event = _refund_call(
        {"order_id": 1, "amount": 5, "reason": "x", "Idempotency-Key": "model-key-1"}
    )
    out = interceptor.lambda_handler(event, None)
    args = out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]
    assert args["Idempotency-Key"] != "model-key-1"
    assert len(args["Idempotency-Key"]) == 45


def test_mcp_does_not_touch_non_refund_tool_calls():
    event = {
        "mcp": {
            "gatewayRequest": {
                "headers": {"Authorization": "Bearer abc"},
                "body": {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "orderdesk-api-target___get_orders",
                        "arguments": {"order_id": 10473},
                    },
                },
            }
        }
    }
    out = interceptor.lambda_handler(event, None)
    args = out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]
    assert "Idempotency-Key" not in args


def test_mcp_does_not_inject_for_a_read_refunds_tool():
    # A hypothetical read like get_/list refunds must NOT get an Idempotency-Key (only the POST write).
    event = {
        "mcp": {
            "gatewayRequest": {
                "headers": {"Authorization": "Bearer abc"},
                "body": {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "orderdesk-api-target___get_orders_refunds",
                        "arguments": {"order_id": 1},
                    },
                },
            }
        }
    }
    out = interceptor.lambda_handler(event, None)
    args = out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]
    assert "Idempotency-Key" not in args


def test_mcp_refund_with_no_arguments_still_gets_key():
    event = _refund_call({})
    out = interceptor.lambda_handler(event, None)
    args = out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]
    assert args["Idempotency-Key"]
