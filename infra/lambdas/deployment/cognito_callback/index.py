# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Custom-resource handler that registers the deployed CloudFront origin as a Cognito app-client
callback + logout URL.

Why a custom resource: a frontend's CloudFront domain isn't known until its stack deploys, but the
Cognito app client is created earlier in AuthStack with only the localhost dev URL. This handler runs
from AssistFrontendStack and LegacyFrontendStack (both depend on AuthStack) and appends that stack's
CloudFront URL to the client's CallbackURLs + LogoutURLs.

The footgun this handler guards against: ``update_user_pool_client`` is a FULL REPLACE — any field
you omit is reset to its default (cleared). So we ``describe`` the client first and echo back every
updatable field we find, only adding/removing our one URL. On delete we remove the URL again.
"""

import logging

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_idp = boto3.client("cognito-idp")

# Every field UpdateUserPoolClient accepts that we must PRESERVE from the existing client so the
# full-replace update doesn't silently wipe it. (Read-only describe fields like ClientId,
# ClientSecret, CreationDate, LastModifiedDate, UserPoolId are handled separately / excluded.)
_PRESERVE_FIELDS = (
    "ClientName",
    "RefreshTokenValidity",
    "AccessTokenValidity",
    "IdTokenValidity",
    "TokenValidityUnits",
    "ReadAttributes",
    "WriteAttributes",
    "ExplicitAuthFlows",
    "SupportedIdentityProviders",
    "CallbackURLs",
    "LogoutURLs",
    "DefaultRedirectURI",
    "AllowedOAuthFlows",
    "AllowedOAuthScopes",
    "AllowedOAuthFlowsUserPoolClient",
    "AnalyticsConfiguration",
    "PreventUserExistenceErrors",
    "EnableTokenRevocation",
    "EnablePropagateAdditionalUserContextData",
    "AuthSessionValidity",
    "RefreshTokenRotation",
)


def _apply(pool_id: str, client_id: str, urls: list[str], add: bool) -> None:
    desc = _idp.describe_user_pool_client(UserPoolId=pool_id, ClientId=client_id)["UserPoolClient"]

    # Preserve every existing updatable field, then adjust just the two URL lists.
    kwargs: dict = {"UserPoolId": pool_id, "ClientId": client_id}
    for field in _PRESERVE_FIELDS:
        if field in desc:
            kwargs[field] = desc[field]

    for key in ("CallbackURLs", "LogoutURLs"):
        current = list(desc.get(key) or [])
        if add:
            for url in urls:
                if url not in current:
                    current.append(url)
        else:
            current = [u for u in current if u not in urls]
        kwargs[key] = current

    _idp.update_user_pool_client(**kwargs)
    logger.info("Updated client %s (add=%s urls=%s)", client_id, add, urls)


def _urls_from(props: dict) -> list[str]:
    """Accept either a list `Urls` or a single `Url` (back-compat)."""
    urls = props.get("Urls")
    if isinstance(urls, list):
        return [u for u in urls if u]
    single = props.get("Url")
    return [single] if single else []


def on_event(event, _context):
    request_type = event["RequestType"]
    props = event["ResourceProperties"]
    pool_id = props["UserPoolId"]
    client_id = props["ClientId"]
    urls = _urls_from(props)
    physical_id = f"{client_id}-cf-callback"

    if request_type in ("Create", "Update"):
        _apply(pool_id, client_id, urls, add=True)
    elif request_type == "Delete":
        try:
            _apply(pool_id, client_id, urls, add=False)
        except _idp.exceptions.ResourceNotFoundException:
            # The pool/client is already gone (AuthStack tore down) — nothing to clean up.
            logger.info("Client/pool already deleted; skipping callback-URL cleanup")

    return {"PhysicalResourceId": physical_id}
