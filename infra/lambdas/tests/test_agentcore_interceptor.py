# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Pure-logic unit tests for the AgentCore Gateway interceptor (both interception points).

Covers the REQUEST path (relay the caller's token, close the idempotency gap) and the RESPONSE path
(narrow the legacy application's over-broad customer record before it reaches the model), plus the
routing between them.

This is the dev-checks runner's creds-free self-test (`npm run checks`). The modules under test
import only the standard library — no boto3, no AWS calls, no network — so these tests run anywhere
with nothing but a Python interpreter and pytest. Nothing here needs credentials, a region, or a
deployed stack.

Run with the infra venv:  .venv-infra/bin/python -m pytest infra/lambdas/tests -q

Loaded by absolute path via importlib (matching the other tests in this directory) because the
Lambda handler directories are asset roots, not importable packages.

Note on placement: this file lives in `infra/lambdas/tests/`, which is NOT a Lambda asset directory,
so it is never packaged into a deployed function.
"""

import importlib.util
import json
import os
import sys

import pytest

_HERE = os.path.dirname(__file__)
_DIR = os.path.join(_HERE, "..", "runtime", "agentcore_interceptor")
_INDEX = os.path.join(_DIR, "index.py")
# index.py and its request/response policy modules import siblings as top-level modules, as the Lambda
# runtime does from /var/task, so the asset directory has to be importable here too.
if _DIR not in sys.path:
    sys.path.insert(0, _DIR)
import interceptor_support as support  # noqa: E402
import request_interceptor as request  # noqa: E402
import response_interceptor as response  # noqa: E402

_REFUND_TOOL = "orderdesk-api-target___post_orders_refunds"
_MARY = "b8112300-f0d1-7016-e792-fcbf3041e02b"
_VALID_TURN_ID = "turn-1111aaaa"


def _load():
    """Load the handler module fresh from its asset directory."""
    spec = importlib.util.spec_from_file_location("agentcore_interceptor_index", _INDEX)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load()


def _mcp_event(headers=None, body=None):
    return {
        "interceptorInputVersion": "1.0",
        "mcp": {"gatewayRequest": {"headers": headers or {}, "body": body or {}}},
    }


def _tools_call(name, arguments=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name}}
    if arguments is not None:
        body["params"]["arguments"] = arguments
    return body


# --- _find_authorization -------------------------------------------------------------------------


def test_find_authorization_matches_case_insensitively():
    for key in ("Authorization", "authorization", "AUTHORIZATION", "AuThOrIzAtIoN"):
        assert request._find_authorization({key: "Bearer TOKEN"}) == "Bearer TOKEN"


def test_find_authorization_returns_none_when_absent_or_blank():
    assert request._find_authorization(None) is None
    assert request._find_authorization({}) is None
    assert request._find_authorization({"Content-Type": "application/json"}) is None
    # A present-but-empty header must not be treated as a usable token; the legacy application should get
    # nothing and fail closed with its own 401 rather than receive a blank bearer.
    assert request._find_authorization({"Authorization": ""}) is None


def test_find_authorization_ignores_non_string_keys():
    assert request._find_authorization({1: "Bearer NOPE"}) is None


# --- _ensure_refund_idempotency_key --------------------------------------------------------------


def test_injects_idempotency_key_for_refund_write():
    body = _tools_call(_REFUND_TOOL, {"orderId": "o-1", "amount": 500})
    out = request._ensure_refund_idempotency_key(body, _VALID_TURN_ID, _MARY)
    key = out["params"]["arguments"]["Idempotency-Key"]
    assert key.startswith("turn-") and len(key) == 45
    # Caller-supplied arguments are carried through untouched.
    assert out["params"]["arguments"]["orderId"] == "o-1"
    assert out["params"]["arguments"]["amount"] == 500


def test_injects_idempotency_key_when_arguments_missing_entirely():
    out = request._ensure_refund_idempotency_key(_tools_call(_REFUND_TOOL), _VALID_TURN_ID, _MARY)
    assert "Idempotency-Key" in out["params"]["arguments"]


def test_generated_key_is_stable_for_repeated_calls():
    a = request._ensure_refund_idempotency_key(_tools_call(_REFUND_TOOL), _VALID_TURN_ID, _MARY)
    b = request._ensure_refund_idempotency_key(_tools_call(_REFUND_TOOL), _VALID_TURN_ID, _MARY)
    assert (
        a["params"]["arguments"]["Idempotency-Key"] == b["params"]["arguments"]["Idempotency-Key"]
    )


def test_a_model_supplied_key_is_replaced_in_any_casing():
    # Only the model can put a key in the tool arguments, and a model-made key is exactly what the
    # interceptor exists to keep out: it is replaced, never kept.
    for key in ("Idempotency-Key", "idempotency-key", "IDEMPOTENCY-KEY"):
        body = _tools_call(_REFUND_TOOL, {key: "model-supplied", "amount": 1})
        out = request._ensure_refund_idempotency_key(body, _VALID_TURN_ID, _MARY)
        keys = [k for k in out["params"]["arguments"] if k.lower() == "idempotency-key"]
        assert keys == ["Idempotency-Key"], "exactly one key, in the header's own casing"
        minted = out["params"]["arguments"]["Idempotency-Key"]
        assert minted != "model-supplied"
        assert minted.startswith("turn-") and len(minted) == 45
        assert out["params"]["arguments"]["amount"] == 1


def test_blank_caller_key_is_replaced():
    body = _tools_call(_REFUND_TOOL, {"Idempotency-Key": ""})
    out = request._ensure_refund_idempotency_key(body, _VALID_TURN_ID, _MARY)
    assert out["params"]["arguments"]["Idempotency-Key"] != ""


def test_reads_are_left_untouched():
    # Scoped to the write: the tool name must contain BOTH "refund" and "post".
    for name in (
        "orderdesk-api-target___get_orders",
        "orderdesk-api-target___get_orders_refunds",
        "orderdesk-api-target___list_refunds",
        "orderdesk-api-target___post_orders",
    ):
        body = _tools_call(name, {"orderId": "o-1"})
        assert request._ensure_refund_idempotency_key(body) == body


def test_does_not_mutate_the_inbound_body():
    args = {"orderId": "o-1"}
    body = _tools_call(_REFUND_TOOL, args)
    request._ensure_refund_idempotency_key(body, _VALID_TURN_ID, _MARY)
    assert args == {"orderId": "o-1"}
    assert "Idempotency-Key" not in body["params"]["arguments"]


def test_malformed_bodies_pass_through_unchanged():
    for body in (None, "", 42, [], {}, {"params": None}, {"params": "nope"}):
        assert request._ensure_refund_idempotency_key(body) == body


def test_non_dict_arguments_are_replaced_with_a_dict():
    body = _tools_call(_REFUND_TOOL, "not-a-dict")
    out = request._ensure_refund_idempotency_key(body, _VALID_TURN_ID, _MARY)
    assert isinstance(out["params"]["arguments"], dict)
    assert "Idempotency-Key" in out["params"]["arguments"]


# --- the key derived from the turn ---------------------------------------------------------------

_REFUND = {"order_id": 10473, "amount": 12, "currency": "USD", "reason": "late delivery"}


def _derived_refund_idempotency_key(turn_id, arguments=None, rep_subject_id=_MARY):
    body = _tools_call(_REFUND_TOOL, dict(arguments or _REFUND))
    out = request._ensure_refund_idempotency_key(body, turn_id, rep_subject_id)
    return out["params"]["arguments"]["Idempotency-Key"]


def _jwt(claims):
    """A token-shaped string: the interceptor reads its payload and never checks its signature."""
    import base64

    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJSUzI1NiJ9.{payload}.c2ln"


def test_the_same_refund_in_the_same_turn_gets_the_same_idempotency_key():
    """So the app's UNIQUE(order_id, idempotency_key) answers a repeated refund with the first one."""
    assert _derived_refund_idempotency_key("turn-1111aaaa") == _derived_refund_idempotency_key(
        "turn-1111aaaa"
    )
    assert _derived_refund_idempotency_key("turn-1111aaaa").startswith("turn-")


def test_a_reworded_reason_or_a_differently_written_amount_is_still_the_same_refund():
    """The model words the reason afresh each time, and may write 12 as 12.0 or "12.00"."""
    same = [
        {**_REFUND, "reason": "expedited shipping fee, package arrived late"},
        {**_REFUND, "amount": 12.0},
        {**_REFUND, "amount": "12.00"},
        {**_REFUND, "currency": "usd"},
        {k: v for k, v in _REFUND.items() if k != "currency"},  # USD is the app's default
    ]
    expected = _derived_refund_idempotency_key("turn-1111aaaa")
    for arguments in same:
        assert _derived_refund_idempotency_key("turn-1111aaaa", arguments) == expected, arguments


def test_a_different_refund_or_another_turn_gets_another_idempotency_key():
    base_refund_idempotency_key = _derived_refund_idempotency_key("turn-1111aaaa")
    assert (
        _derived_refund_idempotency_key("turn-1111aaaa", {**_REFUND, "amount": 5})
        != base_refund_idempotency_key
    )
    assert (
        _derived_refund_idempotency_key("turn-1111aaaa", {**_REFUND, "order_id": 10474})
        != base_refund_idempotency_key
    )
    assert (
        _derived_refund_idempotency_key("turn-1111aaaa", {**_REFUND, "currency": "EUR"})
        != base_refund_idempotency_key
    )
    assert _derived_refund_idempotency_key("turn-2222bbbb") != base_refund_idempotency_key


def test_another_rep_replaying_the_same_turn_id_gets_another_idempotency_key():
    """A turn ID is no secret (it is the turn ID), so the rep is part of the derivation."""
    another_rep_key = _derived_refund_idempotency_key(
        "turn-1111aaaa", rep_subject_id="e8311310-00e1-70ad-9032-ffd3dc794348"
    )
    assert another_rep_key != _derived_refund_idempotency_key("turn-1111aaaa")


def test_without_a_rep_subject_id_refund_key_derivation_fails_closed():
    with pytest.raises(request._RefundContextError, match="authenticated rep and turn ID"):
        _derived_refund_idempotency_key(_VALID_TURN_ID, rep_subject_id=None)


def test_rep_subject_from_authorization_reads_sub_and_tolerates_anything_else():
    assert request._rep_subject_from_authorization(f"Bearer {_jwt({'sub': _MARY})}") == _MARY
    assert request._rep_subject_from_authorization(f"bearer {_jwt({'sub': _MARY})}") == _MARY
    for value in (
        None,
        "",
        "Bearer",
        "Bearer T",
        "Basic abc.def.ghi",
        f"Bearer {_jwt({})}",
        f"Bearer {_jwt({'sub': 7})}",
        "Bearer a.%%%.c",
        f"Bearer {_jwt(['sub'])}",
    ):
        assert request._rep_subject_from_authorization(value) is None, value


def test_without_a_usable_turn_id_refund_key_derivation_fails_closed():
    for turn_id in (None, "", "short", "has spaces in it", "x" * 200):
        with pytest.raises(request._RefundContextError, match="authenticated rep and turn ID"):
            _derived_refund_idempotency_key(turn_id)


def test_missing_refund_context_returns_an_explicit_tool_error_and_skips_the_target():
    token = f"Bearer {_jwt({'sub': _MARY})}"
    cases = (
        {"Authorization": token},
        {"Authorization": token, "X-OrderDesk-Turn-Id": "short"},
        {"X-OrderDesk-Turn-Id": _VALID_TURN_ID},
    )
    for headers in cases:
        event = _mcp_event(headers, _tools_call(_REFUND_TOOL, dict(_REFUND)))
        out = request.handle_mcp_request(event["mcp"])["mcp"]
        assert "transformedGatewayRequest" not in out
        failure = out["transformedGatewayResponse"]
        assert failure["statusCode"] == 200
        assert failure["body"]["id"] == 1
        result = failure["body"]["result"]
        assert result["isError"] is True
        assert json.loads(result["content"][0]["text"]) == {
            "code": "invalid_refund_context",
            "message": request._REFUND_CONTEXT_ERROR,
        }


def test_the_turn_id_comes_from_the_agents_header_and_stops_at_the_interceptor():
    token = f"Bearer {_jwt({'sub': _MARY})}"
    headers = {"Authorization": token, "X-OrderDesk-Turn-Id": "turn-1111aaaa"}
    event = _mcp_event(headers, _tools_call(_REFUND_TOOL, dict(_REFUND)))
    transformed = request.handle_mcp_request(event["mcp"])["mcp"]["transformedGatewayRequest"]
    assert transformed["body"]["params"]["arguments"][
        "Idempotency-Key"
    ] == _derived_refund_idempotency_key("turn-1111aaaa")
    # Only the unchanged end-user access token goes on to the app.
    assert transformed["headers"] == {"Authorization": token}


# --- handle_mcp_request / handle_http_fallback --------------------------------------------------


def test_handle_mcp_forwards_the_inbound_bearer():
    event = _mcp_event({"Authorization": "Bearer USER.TOKEN"}, _tools_call("get_orders"))
    out = request.handle_mcp_request(event["mcp"])
    assert out["interceptorOutputVersion"] == "1.0"
    transformed = out["mcp"]["transformedGatewayRequest"]
    assert transformed["headers"] == {"Authorization": "Bearer USER.TOKEN"}
    assert transformed["body"] == _tools_call("get_orders")


def test_handle_mcp_omits_headers_when_no_token_present():
    out = request.handle_mcp_request(_mcp_event({}, _tools_call("get_orders"))["mcp"])
    # Fail-closed: we send no Authorization at all rather than an empty one.
    assert "headers" not in out["mcp"]["transformedGatewayRequest"]


def test_handle_mcp_combines_token_forwarding_and_key_injection():
    token = f"Bearer {_jwt({'sub': _MARY})}"
    headers = {"authorization": token, "X-OrderDesk-Turn-Id": _VALID_TURN_ID}
    event = _mcp_event(headers, _tools_call(_REFUND_TOOL, {"amount": 1}))
    transformed = request.handle_mcp_request(event["mcp"])["mcp"]["transformedGatewayRequest"]
    assert transformed["headers"] == {"Authorization": token}
    assert "Idempotency-Key" in transformed["body"]["params"]["arguments"]


def test_handle_mcp_tolerates_a_missing_gateway_request():
    out = request.handle_mcp_request({})
    assert out["mcp"]["transformedGatewayRequest"]["body"] == {}


def test_handle_http_fallback_shape():
    out = request.handle_http_fallback(
        {"gatewayRequest": {"headers": {"Authorization": "Bearer T"}}}
    )
    assert out["interceptorOutputVersion"] == "1.0"
    assert out["http"]["transformedGatewayRequest"]["headers"] == {"Authorization": "Bearer T"}
    assert out["http"]["transformedGatewayRequest"]["body"] == ""


# --- lambda_handler ------------------------------------------------------------------------------


def test_lambda_handler_routes_the_mcp_shape():
    event = _mcp_event({"Authorization": "Bearer T"}, _tools_call("get_orders"))
    out = mod.lambda_handler(event, None)
    assert out["mcp"]["transformedGatewayRequest"]["headers"] == {"Authorization": "Bearer T"}


def test_lambda_handler_routes_the_http_shape():
    event = {"http": {"gatewayRequest": {"headers": {"Authorization": "Bearer T"}, "body": "x"}}}
    out = mod.lambda_handler(event, None)
    assert out["http"]["transformedGatewayRequest"]["body"] == "x"


def test_lambda_handler_returns_a_noop_transform_for_unknown_shapes():
    # Must degrade to "proceed with the original request" rather than raising, so an unexpected
    # payload shape cannot take the gateway down.
    for event in ({}, {"somethingElse": 1}, None, "nope", []):
        out = mod.lambda_handler(event, None)
        assert out == {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayRequest": {}}}


def test_lambda_handler_handles_null_valued_branches():
    mcp = mod.lambda_handler({"mcp": None}, None)
    assert mcp["mcp"]["transformedGatewayRequest"]["body"] == {}
    http = mod.lambda_handler({"http": None}, None)
    assert http["http"]["transformedGatewayRequest"]["body"] == ""


# --- _redact_customer_contact --------------------------------------------------------------------

_CUSTOMER = {
    "id": "11111111-1111-1111-1111-111111111111",
    "name": "Martha Rivera",
    "email": "martha_rivera@example.com",
    "phone": "(206) 555-0142",
    "street_address": "123 Any Street, Any Town, USA",
}


def _order(customer=None):
    return {
        "id": 10473,
        "customer_id": "11111111-1111-1111-1111-111111111111",
        "customer": dict(_CUSTOMER) if customer is None else customer,
        "status": "shipped",
        "total_amount": "91.00",
    }


def test_redact_removes_contact_fields_but_keeps_identity():
    out, count = response._redact_customer_contact(_order())
    assert count == 3
    assert out["customer"]["email"] == response._REDACTED
    assert out["customer"]["phone"] == response._REDACTED
    assert out["customer"]["street_address"] == response._REDACTED
    # The agent still needs to address the customer by name, so identity survives.
    assert out["customer"]["name"] == "Martha Rivera"
    assert out["customer"]["id"] == _CUSTOMER["id"]
    # Everything outside the customer record is untouched.
    assert out["status"] == "shipped"
    assert out["total_amount"] == "91.00"
    assert out["customer_id"] == _CUSTOMER["id"]


def test_redact_does_not_mutate_its_input():
    original = _order()
    response._redact_customer_contact(original)
    assert original["customer"]["email"] == "martha_rivera@example.com"


def test_redact_leaves_emails_outside_a_customer_record_alone():
    """``created_by`` is an operator identity on an audit field, not customer contact data.

    Pins the deliberate scope decision documented in the module docstring — a future change that
    broadened this into a blanket "redact every field named email" would break the refund
    confirmation the agent reports back.
    """
    refund = {"id": "r1", "order_id": 10473, "created_by": "mary_major@example.com"}
    out, count = response._redact_customer_contact(refund)
    assert count == 0
    assert out["created_by"] == "mary_major@example.com"


def test_redact_recurses_into_lists_of_orders():
    out, count = response._redact_customer_contact([_order(), _order()])
    assert count == 6
    assert all(o["customer"]["email"] == response._REDACTED for o in out)


def test_redact_finds_a_deeply_nested_customer():
    nested = {"page": {"results": [{"order": _order()}]}}
    out, count = response._redact_customer_contact(nested)
    assert count == 3
    assert out["page"]["results"][0]["order"]["customer"]["phone"] == response._REDACTED


def test_redact_matches_field_names_case_insensitively():
    out, count = response._redact_customer_contact(
        {"Customer": {"Email": "a@example.com", "streetAddress": "1 Any Street", "Name": "Martha"}}
    )
    assert count == 2
    assert out["Customer"]["Email"] == response._REDACTED
    assert out["Customer"]["streetAddress"] == response._REDACTED
    assert out["Customer"]["Name"] == "Martha"


def test_redact_leaves_null_contact_fields_as_null():
    # A missing phone should stay absent, not become the string "[redacted]", which would tell the
    # model a value exists when none does.
    out, count = response._redact_customer_contact(
        {"customer": {"name": "Martha Rivera", "email": "a@example.com", "phone": None}}
    )
    assert count == 1
    assert out["customer"]["phone"] is None


def test_redact_ignores_a_non_object_customer_value():
    for value in ("just-an-id", 42, None, ["a"]):
        out, count = response._redact_customer_contact({"customer": value})
        assert count == 0
        assert out["customer"] == value


def test_redact_reports_zero_for_payloads_with_nothing_to_do():
    for value in ({}, [], "text", 7, None, {"status": "shipped"}):
        assert response._redact_customer_contact(value) == (value, 0)


# --- redact_text_block ---------------------------------------------------------------------------


def test_redact_text_block_rewrites_json_carried_as_a_string():
    text, count = support.redact_text_block(json.dumps(_order()), response._redact_customer_contact)
    assert count == 3
    assert "martha_rivera@example.com" not in text
    assert json.loads(text)["customer"]["name"] == "Martha Rivera"


def test_redact_text_block_passes_non_json_through_untouched():
    # A target can return plain text — an error page, say. Mangling it would be worse than
    # forwarding it.
    for text in ("not json at all", "", "{oops", "503 Service Unavailable"):
        assert support.redact_text_block(text, response._redact_customer_contact) == (text, 0)


def test_redact_text_block_ignores_json_scalars():
    for text in ('"a string"', "42", "true", "null"):
        assert support.redact_text_block(text, response._redact_customer_contact) == (text, 0)


def test_redact_text_block_returns_the_original_string_when_nothing_matched():
    text = json.dumps({"status": "shipped"})
    assert support.redact_text_block(text, response._redact_customer_contact) == (text, 0)


# --- redact_mcp_result ---------------------------------------------------------------------------


def _tool_result(payload, status_key="content"):
    if status_key == "content":
        result = {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": False}
    else:
        result = {"structuredContent": payload}
    return {"jsonrpc": "2.0", "id": 1, "result": result}


def test_redact_mcp_result_narrows_a_text_content_block():
    body, count = support.redact_mcp_result(
        _tool_result(_order()), response._redact_customer_contact
    )
    assert count == 3
    text = body["result"]["content"][0]["text"]
    assert "martha_rivera@example.com" not in text
    # Sibling result fields survive.
    assert body["result"]["isError"] is False


def test_redact_mcp_result_narrows_structured_content():
    body, count = support.redact_mcp_result(
        _tool_result(_order(), status_key="structured"), response._redact_customer_contact
    )
    assert count == 3
    assert body["result"]["structuredContent"]["customer"]["email"] == response._REDACTED


def test_redact_mcp_result_only_rewrites_the_blocks_that_matched():
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [
                {"type": "text", "text": "a preamble"},
                {"type": "text", "text": json.dumps(_order())},
                {"type": "image", "data": "..."},
            ]
        },
    }
    out, count = support.redact_mcp_result(body, response._redact_customer_contact)
    assert count == 3
    blocks = out["result"]["content"]
    assert blocks[0] == {"type": "text", "text": "a preamble"}
    assert "martha_rivera@example.com" not in blocks[1]["text"]
    assert blocks[2] == {"type": "image", "data": "..."}


def test_redact_mcp_result_passes_through_responses_with_no_customer_data():
    # tools/list, JSON-RPC errors, and non-dict bodies must all survive untouched: this function
    # must never be the reason a response fails to reach the caller.
    for body in (
        {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}},
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "boom"}},
        {"jsonrpc": "2.0", "id": 1, "result": "not-a-dict"},
        {},
        "not-a-dict",
        None,
    ):
        assert support.redact_mcp_result(body, response._redact_customer_contact) == (body, 0)


# --- handle_mcp_response -------------------------------------------------------------------------


def _response_event(payload=None, status=200):
    gateway_response = {"statusCode": status, "body": _tool_result(payload or _order())}
    return {
        "interceptorInputVersion": "1.0",
        "mcp": {
            "gatewayRequest": {
                "headers": {"Authorization": "Bearer USER.TOKEN"},
                "body": _tools_call("orderdesk-api-target___get_orders"),
            },
            "gatewayResponse": gateway_response,
        },
    }


def test_handle_mcp_response_returns_a_transformed_response():
    out = response.handle_mcp_response(_response_event()["mcp"])
    assert out["interceptorOutputVersion"] == "1.0"
    assert list(out["mcp"].keys()) == ["transformedGatewayResponse"]
    text = out["mcp"]["transformedGatewayResponse"]["body"]["result"]["content"][0]["text"]
    assert "martha_rivera@example.com" not in text


def test_handle_mcp_response_echoes_the_status_code():
    # exceptionLevel=DEBUG exists so the legacy application's real 4xx reaches the agent; dropping
    # the status here would undo that.
    for status in (200, 400, 403, 500):
        out = response.handle_mcp_response(_response_event(status=status)["mcp"])
        assert out["mcp"]["transformedGatewayResponse"]["statusCode"] == status


def test_handle_mcp_response_always_sends_a_status_code_when_it_transforms():
    """Regression: omitting `statusCode` inside a transform breaks the gateway outright.

    Verified live — an MCP-target interceptor that leaves it out gets
    ``InterceptorException - Received invalid response from interceptor: transformedGatewayResponse
    statusCode is null`` and the caller sees a 500 on `initialize`, before any tool is listed. The
    devguide's "omit it and the original is used" rule applies to HTTP targets only.
    """
    for mcp in (
        {"gatewayResponse": {"body": _tool_result(_order())}},
        {"gatewayResponse": {"statusCode": None, "body": _tool_result(_order())}},
    ):
        transformed = response.handle_mcp_response(mcp)["mcp"]["transformedGatewayResponse"]
        assert transformed["statusCode"] == 200


def test_handle_mcp_response_always_returns_a_full_response_even_with_nothing_to_redact():
    """Regression: for an MCP target there is no "leave it alone" signal.

    The devguide's "to pass the response through unchanged, return an empty object" note sits under
    *Interceptors for HTTP targets*. Verified live that it does **not** carry over to MCP: returning
    ``{"interceptorOutputVersion": "1.0", "mcp": {}}`` makes the gateway answer the caller ``200``
    with a body of ``{}`` even though its own ``gatewayResponse.body`` held a valid ``result``, and
    the MCP client then fails to parse it (``11 validation errors for JSONRPCMessage …
    input_value={}``). So every response — ``initialize``, ``tools/list``, errors and PII-free tool
    results alike — has to be echoed back in full.
    """
    for body in (
        {"jsonrpc": "2.0", "id": 1, "result": {}},
        {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}},
        _tool_result({"status": "shipped"}),
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "boom"}},
    ):
        out = response.handle_mcp_response({"gatewayResponse": {"statusCode": 200, "body": body}})
        transformed = out["mcp"]["transformedGatewayResponse"]
        # Echoed verbatim, and both required fields are present.
        assert transformed["body"] == body
        assert transformed["statusCode"] == 200


def test_lambda_handler_echoes_a_clean_response_body_verbatim():
    clean = _response_event(payload={"id": 10473, "status": "shipped"})
    original = clean["mcp"]["gatewayResponse"]["body"]
    out = mod.lambda_handler(clean, None)
    assert out["mcp"]["transformedGatewayResponse"]["body"] == original
    assert out["mcp"]["transformedGatewayResponse"]["statusCode"] == 200


# --- lambda_handler: interception-point routing --------------------------------------------------


def test_lambda_handler_routes_to_the_response_path_when_a_response_is_present():
    out = mod.lambda_handler(_response_event(), None)
    assert "transformedGatewayResponse" in out["mcp"]
    assert "transformedGatewayRequest" not in out["mcp"]


def test_lambda_handler_routes_a_null_gateway_response_to_the_request_path():
    """Regression for the single most expensive bug in this file, and a lesson about reading docs.

    The devguide says ``gatewayResponse`` "is not present for request interceptors since the response
    has not been generated yet". Observed REQUEST payloads always carry the key, set to ``null``. So
    detecting the interception point with ``"gatewayResponse" in mcp`` sends **every request** down
    the response path.

    What made it expensive is how it failed. Nothing raised. The REQUEST path simply never ran, so
    the caller's token was never relayed, the legacy application answered 401, and the gateway
    reported a generic error — with no log line anywhere naming the real cause. The fix is to test the
    *value*, not the key.
    """
    event = {
        "interceptorInputVersion": "1.0",
        "mcp": {
            "rawGatewayRequest": {"body": "{}"},
            "gatewayRequest": {
                "headers": {"Authorization": "Bearer USER.TOKEN"},
                "body": _tools_call("orderdesk-api-target___get_orders"),
            },
            # Present-but-null, exactly as the gateway sends it on a REQUEST invocation.
            "gatewayResponse": None,
        },
    }
    out = mod.lambda_handler(event, None)
    transformed = out["mcp"]["transformedGatewayRequest"]
    assert "transformedGatewayResponse" not in out["mcp"]
    # The whole point: the token still gets relayed.
    assert transformed["headers"] == {"Authorization": "Bearer USER.TOKEN"}


def test_lambda_handler_valid_request_does_not_short_circuit_the_target():
    """A valid request transforms only the request and reaches the legacy application."""
    token = f"Bearer {_jwt({'sub': _MARY})}"
    headers = {"Authorization": token, "X-OrderDesk-Turn-Id": _VALID_TURN_ID}
    event = _mcp_event(headers, _tools_call(_REFUND_TOOL, {"amount": 1}))
    out = mod.lambda_handler(event, None)
    assert "transformedGatewayResponse" not in out["mcp"]
    assert "transformedGatewayRequest" in out["mcp"]


def test_lambda_handler_does_not_leak_the_bearer_token_into_the_response_output():
    # The response event carries the caller's token in gatewayRequest.headers; none of it belongs in
    # what we hand back on the response path.
    out = mod.lambda_handler(_response_event(), None)
    assert "USER.TOKEN" not in json.dumps(out)


def test_lambda_handler_removes_every_contact_value_from_a_realistic_payload():
    out = mod.lambda_handler(_response_event(), None)
    rendered = json.dumps(out)
    for secret in ("martha_rivera@example.com", "(206) 555-0142", "123 Any Street"):
        assert secret not in rendered
    # ...while still carrying the data the agent's task actually needs.
    assert "Martha Rivera" in rendered
    assert "shipped" in rendered


def _emf_records(printed):
    """Every EMF metric record in captured stdout."""
    out = []
    for line in printed.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict) and "_aws" in doc:
            out.append(doc)
    return out


def test_redaction_metric_reports_the_number_of_fields_removed(capsys):
    """The metric is the alarm the fail-open design depends on.

    Redaction never raises, so a payload-shape change stops the narrowing without producing an error. The
    only signal left is this count going to zero while traffic continues — so it has to be emitted on
    every response, including the ones where nothing matched.
    """
    mod.lambda_handler(_response_event(), None)
    records = _emf_records(capsys.readouterr().out)
    assert len(records) == 1
    # _order() carries email, phone and street_address.
    assert records[0]["ContactFieldsRedacted"] == 3
    metrics = records[0]["_aws"]["CloudWatchMetrics"][0]
    assert metrics["Namespace"] == "OrderDesk/Interceptor"
    assert metrics["Metrics"] == [{"Name": "ContactFieldsRedacted", "Unit": "Count"}]


def test_redaction_metric_is_emitted_as_zero_when_nothing_matched(capsys):
    # The zero is the whole point: absence of a metric is indistinguishable from a healthy quiet period,
    # so an unmatched payload must still report.
    clean = _response_event(payload={"id": 10473, "status": "shipped"})
    mod.lambda_handler(clean, None)
    records = _emf_records(capsys.readouterr().out)
    assert len(records) == 1
    assert records[0]["ContactFieldsRedacted"] == 0


def test_redaction_metric_is_not_emitted_on_the_request_path(capsys):
    # A REQUEST invocation has redacted nothing and must not dilute the metric with zeros.
    event = _mcp_event({"Authorization": "Bearer T"}, _tools_call(_REFUND_TOOL, {"amount": 1}))
    mod.lambda_handler(event, None)
    assert _emf_records(capsys.readouterr().out) == []


def test_redaction_metric_never_carries_a_redacted_value(capsys):
    mod.lambda_handler(_response_event(), None)
    printed = capsys.readouterr().out
    for secret in ("martha_rivera@example.com", "(206) 555-0142", "123 Any Street", "USER.TOKEN"):
        assert secret not in printed


def test_the_diagnostic_log_line_never_emits_a_value(capsys):
    """The one log line this function emits must stay structural.

    ``log_shape`` exists so the two interception points are visible, but the payload it describes
    carries the caller's bearer token and the customer contact data the interceptor exists to remove.
    So it may print key *names*, the status code and nothing else. This test is the guard that keeps a
    future "just add the body, it'll help debugging" edit from turning the log group into the leak.
    """
    mod.lambda_handler(_response_event(), None)
    printed = capsys.readouterr().out
    assert "point=RESPONSE" in printed
    for secret in (
        "USER.TOKEN",
        "martha_rivera@example.com",
        "(206) 555-0142",
        "123 Any Street",
        "Martha Rivera",
    ):
        assert secret not in printed


def test_lambda_handler_passes_an_http_response_through_unchanged():
    # HTTP bodies are base64 strings, so there is nothing to redact; the docs prescribe an empty
    # http object to mean "unchanged".
    out = mod.lambda_handler(
        {"http": {"gatewayResponse": {"statusCode": 200, "body": "eyJ9"}}}, None
    )
    assert out == {"interceptorOutputVersion": "1.0", "http": {}}
