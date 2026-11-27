# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for the answer socket's $connect authorizer and connect/disconnect handler.

Run with the infra venv:  .venv-infra/bin/python -m pytest infra/lambdas -q
(the venv needs PyJWT[crypto], as the Lambda's requirements files pin it)
"""

import importlib.util
import logging
import os
import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

_HERE = os.path.dirname(__file__)
_ISSUER = "https://cognito-idp.us-west-2.amazonaws.com/us-west-2_pool"
_CLIENT = "spa-client"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_ARN = "arn:aws:execute-api:us-west-2:111:abc/live/$connect"


class _FakeDdb:
    def __init__(self):
        self.items: dict = {}

    def put_item(self, TableName=None, Item=None):  # noqa: N803
        self.items[Item["connectionId"]["S"]] = Item

    def delete_item(self, TableName=None, Key=None):  # noqa: N803
        self.items.pop(Key["connectionId"]["S"], None)


@pytest.fixture
def mod(monkeypatch):
    os.environ.update(
        COGNITO_ISSUER=_ISSUER, COGNITO_CLIENT_ID=_CLIENT, CONNECTIONS_TABLE="connections"
    )
    path = os.path.join(_HERE, "..", "runtime", "answer_socket", "index.py")
    spec = importlib.util.spec_from_file_location("answer_socket_index", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The pool's JWKS, without the network: the public half of _KEY.
    module._jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=_KEY.public_key())
    )
    module._ddb = _FakeDdb()
    return module


def _token(key=_KEY, **overrides) -> str:
    claims = {
        "sub": "68819350-6081-7004-a1b2-000000000001",
        "iss": _ISSUER,
        "client_id": _CLIENT,
        "token_use": "access",
        "exp": int(time.time()) + 600,
        **overrides,
    }
    return jwt.encode(claims, key, algorithm="RS256")


def _connect_event(protocols: str | None):
    headers = {} if protocols is None else {"Sec-WebSocket-Protocol": protocols}
    return {"headers": headers, "methodArn": _ARN}


def _effect(result: dict) -> str:
    return result["policyDocument"]["Statement"][0]["Effect"]


def test_a_valid_access_token_offered_as_a_subprotocol_is_allowed(mod):
    result = mod.authorize(_connect_event(f"orderdesk.v1, bearer.{_token()}"), None)
    assert _effect(result) == "Allow"
    assert result["policyDocument"]["Statement"][0]["Resource"] == _ARN
    assert result["context"]["sub"] == "68819350-6081-7004-a1b2-000000000001"
    assert result["context"]["exp"] > time.time()


@pytest.mark.parametrize(
    "protocols",
    [
        None,  # nothing offered
        "orderdesk.v1",  # no token
        f"bearer.{_token()}",  # a token without the protocol the handshake must answer with
        f"orderdesk.v1, bearer.{_token(exp=int(time.time()) - 5)}",  # expired
        # "id" is the public token_use claim discriminator, not a credential.
        f"orderdesk.v1, bearer.{_token(token_use='id')}",  # noqa: S106  # nosec B106
        f"orderdesk.v1, bearer.{_token(client_id='someone-else')}",  # another app's token
        f"orderdesk.v1, bearer.{_token(iss='https://evil.example/pool')}",  # another issuer
        f"orderdesk.v1, bearer.{_token(key=_OTHER_KEY)}",  # not signed by the pool
        "orderdesk.v1, bearer.not-a-jwt",
    ],
)
def test_anything_else_is_denied(mod, protocols):
    assert _effect(mod.authorize(_connect_event(protocols), None)) == "Deny"


def test_rejected_token_value_is_not_logged(mod, caplog):
    presented = "not-a-jwt-secret-marker"
    with caplog.at_level(logging.INFO):
        result = mod.authorize(_connect_event(f"orderdesk.v1, bearer.{presented}"), None)

    assert _effect(result) == "Deny"
    assert presented not in caplog.text
    assert "socket authentication rejected: invalid" in caplog.text


def test_connect_records_the_connection_for_its_rep_and_answers_the_subprotocol(mod):
    event = {
        "requestContext": {
            "routeKey": "$connect",
            "connectionId": "c-1",
            "authorizer": {"sub": "rep-1", "exp": 1_900_000_000},
        }
    }
    out = mod.handler(event, None)
    assert out == {"statusCode": 200, "headers": {"Sec-WebSocket-Protocol": "orderdesk.v1"}}
    assert mod._ddb.items["c-1"] == {
        "connectionId": {"S": "c-1"},
        "sub": {"S": "rep-1"},
        "expiresAt": {"N": "1900000000"},
    }


def test_connect_without_an_authorizer_context_is_refused(mod):
    event = {"requestContext": {"routeKey": "$connect", "connectionId": "c-1"}}
    assert mod.handler(event, None)["statusCode"] == 403
    assert mod._ddb.items == {}


def test_disconnect_forgets_the_connection(mod):
    mod._ddb.items["c-1"] = {"connectionId": {"S": "c-1"}}
    out = mod.handler({"requestContext": {"routeKey": "$disconnect", "connectionId": "c-1"}}, None)
    assert out == {"statusCode": 200}
    assert mod._ddb.items == {}
