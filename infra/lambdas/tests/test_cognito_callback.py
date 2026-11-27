# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for the Cognito callback-URL registration custom-resource handler.

Run with the infra venv:  .venv-infra/bin/python -m pytest infra/lambdas -q
"""

import importlib.util
import os

_HERE = os.path.dirname(__file__)

_URL = "https://d123.cloudfront.net/"
_POOL = "us-west-2_abc"
_CLIENT = "client123"


class _RNF(Exception):
    pass


class FakeIdp:
    class exceptions:  # noqa: N801 (mirrors botocore client.exceptions)
        ResourceNotFoundException = _RNF

    def __init__(self, client_desc):
        self._desc = client_desc
        self.updates = []

    def describe_user_pool_client(self, UserPoolId, ClientId):  # noqa: N803 (boto3 casing)
        if self._desc is None:
            raise _RNF("gone")
        return {"UserPoolClient": self._desc}

    def update_user_pool_client(self, **kwargs):
        self.updates.append(kwargs)
        return {"UserPoolClient": kwargs}


def _load(fake):
    import boto3

    orig = boto3.client
    boto3.client = lambda *_a, **_k: fake  # type: ignore[assignment]
    try:
        path = os.path.join(_HERE, "..", "deployment", "cognito_callback", "index.py")
        spec = importlib.util.spec_from_file_location("cognito_callback_index", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        boto3.client = orig  # type: ignore[assignment]
    return mod


def _event(request_type):
    return {
        "RequestType": request_type,
        "ResourceProperties": {"UserPoolId": _POOL, "ClientId": _CLIENT, "Url": _URL},
    }


def _base_desc():
    # A realistic describe result including read-only fields that MUST NOT be sent back.
    return {
        "ClientId": _CLIENT,
        "UserPoolId": _POOL,
        "ClientName": "orderdesk-spa",
        "CreationDate": "2026-01-01",
        "LastModifiedDate": "2026-01-02",
        "CallbackURLs": ["http://localhost:5173/"],
        "LogoutURLs": ["http://localhost:5173/"],
        "AllowedOAuthFlows": ["code"],
        "AllowedOAuthScopes": ["openid", "email", "profile"],
        "AllowedOAuthFlowsUserPoolClient": True,
        "SupportedIdentityProviders": ["COGNITO"],
        "ExplicitAuthFlows": ["ALLOW_REFRESH_TOKEN_AUTH"],
        "PreventUserExistenceErrors": "ENABLED",
        "EnableTokenRevocation": True,
    }


def test_create_appends_url_and_preserves_all_fields():
    fake = FakeIdp(_base_desc())
    mod = _load(fake)
    mod.on_event(_event("Create"), None)

    assert len(fake.updates) == 1
    upd = fake.updates[0]
    assert _URL in upd["CallbackURLs"]
    assert "http://localhost:5173/" in upd["CallbackURLs"]  # existing kept
    assert _URL in upd["LogoutURLs"]
    # OAuth config preserved (the full-replace footgun this handler guards against).
    assert upd["AllowedOAuthFlows"] == ["code"]
    assert upd["AllowedOAuthScopes"] == ["openid", "email", "profile"]
    assert upd["AllowedOAuthFlowsUserPoolClient"] is True
    assert upd["SupportedIdentityProviders"] == ["COGNITO"]
    assert upd["PreventUserExistenceErrors"] == "ENABLED"
    # Read-only describe fields must NOT be echoed into the update call.
    assert "CreationDate" not in upd
    assert "LastModifiedDate" not in upd


def test_update_is_idempotent_no_duplicate_url():
    desc = _base_desc()
    desc["CallbackURLs"] = ["http://localhost:5173/", _URL]
    desc["LogoutURLs"] = ["http://localhost:5173/", _URL]
    fake = FakeIdp(desc)
    mod = _load(fake)
    mod.on_event(_event("Update"), None)
    upd = fake.updates[0]
    assert upd["CallbackURLs"].count(_URL) == 1


def test_create_appends_multiple_urls_from_list():
    fake = FakeIdp(_base_desc())
    mod = _load(fake)
    # A second distribution's root URL (each frontend has its own distribution, its own root).
    second = "https://d456.cloudfront.net/"
    event = {
        "RequestType": "Create",
        "ResourceProperties": {"UserPoolId": _POOL, "ClientId": _CLIENT, "Urls": [_URL, second]},
    }
    mod.on_event(event, None)
    upd = fake.updates[0]
    assert _URL in upd["CallbackURLs"] and second in upd["CallbackURLs"]
    assert _URL in upd["LogoutURLs"] and second in upd["LogoutURLs"]
    assert "http://localhost:5173/" in upd["CallbackURLs"]  # existing preserved


def test_delete_removes_only_our_url():
    desc = _base_desc()
    desc["CallbackURLs"] = ["http://localhost:5173/", _URL]
    desc["LogoutURLs"] = ["http://localhost:5173/", _URL]
    fake = FakeIdp(desc)
    mod = _load(fake)
    mod.on_event(_event("Delete"), None)
    upd = fake.updates[0]
    assert _URL not in upd["CallbackURLs"]
    assert "http://localhost:5173/" in upd["CallbackURLs"]


def test_delete_tolerates_missing_client():
    fake = FakeIdp(None)  # describe raises ResourceNotFound
    mod = _load(fake)
    # Must not raise.
    result = mod.on_event(_event("Delete"), None)
    assert result["PhysicalResourceId"].startswith(_CLIENT)
    assert fake.updates == []
