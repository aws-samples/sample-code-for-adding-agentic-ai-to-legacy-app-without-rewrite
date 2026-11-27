# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for the user-seeder custom-resource handler (mocked boto3)."""

import importlib.util as _ilu
import json
import logging
import os as _os
from unittest.mock import MagicMock

# Loaded by path under a unique module name, NOT `import index`. Several Lambdas in this tree each have
# an `index.py`, so a plain `import index` binds whichever one pytest imported first and silently gives
# the wrong module to every test file after it. (Same reason infra/lambdas/tests/ uses a _load helper.)
_spec = _ilu.spec_from_file_location(
    "user_seeder_index", _os.path.join(_os.path.dirname(__file__), "index.py")
)
index = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(index)


class _UsernameExists(Exception):
    pass


class _UserNotFound(Exception):
    pass


# Synthetic sentinel held by the mocked secret; it must never reach a log.
_PASSWORD = "REDACTED-TEST-PW-Aa1!"  # noqa: S105  # nosec B105  # pragma: allowlist secret


def _install_mocks(monkeypatch):
    cognito = MagicMock()
    cognito.exceptions.UsernameExistsException = _UsernameExists
    cognito.exceptions.UserNotFoundException = _UserNotFound
    cognito.admin_list_groups_for_user.return_value = {"Groups": []}
    secrets = MagicMock()
    secrets.get_secret_value.return_value = {
        "SecretString": json.dumps({"username": "mary_major@example.com", "password": _PASSWORD})
    }
    # Bypass lazy client construction.
    monkeypatch.setattr(index, "_cognito", cognito)
    monkeypatch.setattr(index, "_secrets", secrets)
    return cognito, secrets


def _event(request_type, group="refund"):
    return {
        "RequestType": request_type,
        "ResourceProperties": {
            "UserPoolId": "us-west-2_pool",
            "ManagedGroups": ["refund", "standard"],
            "Users": [
                {
                    "Username": "mary_major@example.com",
                    "Group": group,
                    "SecretArn": "arn:aws:secretsmanager:us-west-2:111111111111:secret:mary",  # pragma: allowlist secret
                }
            ],
        },
    }


def test_create_provisions_user_permanent_password_and_group(monkeypatch):
    cognito, _ = _install_mocks(monkeypatch)
    result = index.on_event(_event("Create"), None)

    assert result["PhysicalResourceId"] == "orderdesk-users-us-west-2_pool"
    # User created confirmed, with no invitation email (immediately usable).
    _, create_kwargs = cognito.admin_create_user.call_args
    assert create_kwargs["MessageAction"] == "SUPPRESS"
    attrs = {a["Name"]: a["Value"] for a in create_kwargs["UserAttributes"]}
    assert attrs.get("email_verified") == "true"
    # Permanent password set from the secret.
    _, kwargs = cognito.admin_set_user_password.call_args
    assert kwargs["Permanent"] is True
    assert kwargs["Password"] == _PASSWORD
    cognito.admin_add_user_to_group.assert_called_once_with(
        UserPoolId="us-west-2_pool", Username="mary_major@example.com", GroupName="refund"
    )


def test_update_is_idempotent_when_user_exists(monkeypatch):
    cognito, _ = _install_mocks(monkeypatch)
    cognito.admin_create_user.side_effect = _UsernameExists()
    # Should not raise; still sets password + group.
    index.on_event(_event("Update"), None)
    cognito.admin_set_user_password.assert_called_once()
    cognito.admin_add_user_to_group.assert_called_once()


def test_update_removes_stale_managed_group_before_assigning_new_group(monkeypatch):
    cognito, _ = _install_mocks(monkeypatch)
    cognito.admin_create_user.side_effect = _UsernameExists()
    cognito.admin_list_groups_for_user.return_value = {
        "Groups": [{"GroupName": "refund"}, {"GroupName": "managed-elsewhere"}]
    }

    index.on_event(_event("Update", group="standard"), None)

    cognito.admin_remove_user_from_group.assert_called_once_with(
        UserPoolId="us-west-2_pool", Username="mary_major@example.com", GroupName="refund"
    )
    removed = [
        call.kwargs["GroupName"] for call in cognito.admin_remove_user_from_group.call_args_list
    ]
    assert "managed-elsewhere" not in removed
    cognito.admin_add_user_to_group.assert_any_call(
        UserPoolId="us-west-2_pool", Username="mary_major@example.com", GroupName="standard"
    )


def test_group_lookup_follows_pagination(monkeypatch):
    cognito, _ = _install_mocks(monkeypatch)
    cognito.admin_list_groups_for_user.side_effect = [
        {"Groups": [{"GroupName": "standard"}], "NextToken": "next"},
        {"Groups": [{"GroupName": "refund"}]},
    ]

    assert index._group_names(cognito, "us-west-2_pool", "mary_major@example.com") == {
        "standard",
        "refund",
    }
    assert cognito.admin_list_groups_for_user.call_args_list[1].kwargs["NextToken"] == "next"


def test_delete_removes_user_and_ignores_missing(monkeypatch):
    cognito, _ = _install_mocks(monkeypatch)
    cognito.admin_delete_user.side_effect = _UserNotFound()
    # Must not raise even if the user is already gone.
    result = index.on_event(_event("Delete"), None)
    assert result["PhysicalResourceId"] == "orderdesk-users-us-west-2_pool"
    cognito.admin_delete_user.assert_called_once()


def test_password_is_never_logged(monkeypatch, caplog):
    cognito, _ = _install_mocks(monkeypatch)
    with caplog.at_level(logging.DEBUG):
        index.on_event(_event("Create"), None)
        # And on the reconcile path, where the user already exists and the password is set again.
        cognito.admin_create_user.side_effect = _UsernameExists()
        index.on_event(_event("Update"), None)
    # Both paths handled the password, and their log lines were captured, so its absence counts.
    assert cognito.admin_set_user_password.call_count == 2
    assert "Configured user mary_major@example.com in group refund" in caplog.text
    assert "already exists; reconciling" in caplog.text
    assert _PASSWORD not in caplog.text
