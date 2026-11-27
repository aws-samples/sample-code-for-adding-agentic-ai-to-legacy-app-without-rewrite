# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
from tests.conftest import TEST_ORDER_ID

REFUND_PATH = f"/orders/{TEST_ORDER_ID}/refunds"


def _body(amount=12, reason="Refund expedited shipping fee"):
    return {"amount": amount, "currency": "USD", "reason": reason}


def test_mary_can_issue_refund(client, as_mary):
    resp = client.post(REFUND_PATH, json=_body(), headers={"Idempotency-Key": "k-success"})
    assert resp.status_code == 201
    body = resp.json()
    assert float(body["amount"]) == 12.0
    assert body["status"] == "issued"
    # `created_by` is whatever `principal.username` holds, which `conftest` fixes to an email for
    # readability. Do NOT read this as evidence of the value in a deployed environment: the real
    # pool is built with `signInAliases: { email: true }`, so Cognito's username is a generated
    # UUID and a minted access token carries `username = 68819350-6081-...` with no `email` claim
    # at all. This asserts the plumbing (the principal reaches the row), not the claim's format.
    assert body["created_by"] == as_mary.username


def test_idempotent_replay_returns_original(client, as_mary):
    h = {"Idempotency-Key": "k-replay"}
    first = client.post(REFUND_PATH, json=_body(), headers=h)
    assert first.status_code == 201
    again = client.post(REFUND_PATH, json=_body(), headers=h)
    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    # The replay must NOT create a second refund row (no double refund).
    from sqlalchemy import func, select

    from app.db import get_session_factory
    from app.models import Refund

    session = get_session_factory()()
    try:
        count = session.scalar(
            select(func.count()).select_from(Refund).where(Refund.idempotency_key == "k-replay")
        )
    finally:
        session.close()
    assert count == 1


def test_invalid_currency_rejected(client, as_mary):
    resp = client.post(
        REFUND_PATH,
        json={"amount": 12, "currency": "DOLLARS", "reason": "x"},
        headers={"Idempotency-Key": "k-badccy"},
    )
    assert resp.status_code == 422


def test_a_reworded_reason_replays_the_original_refund(client, as_mary):
    h = {"Idempotency-Key": "k-reworded"}
    first = client.post(REFUND_PATH, json=_body(reason="Late delivery"), headers=h)
    assert first.status_code == 201
    again = client.post(REFUND_PATH, json=_body(reason="Shipment arrived late"), headers=h)
    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert again.json()["reason"] == "Late delivery"


def test_same_key_different_payload_conflicts(client, as_mary):
    h = {"Idempotency-Key": "k-conflict"}
    assert client.post(REFUND_PATH, json=_body(amount=12), headers=h).status_code == 201
    conflict = client.post(REFUND_PATH, json=_body(amount=5), headers=h)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "conflict"


def test_missing_idempotency_key_is_400(client, as_mary):
    resp = client.post(REFUND_PATH, json=_body())
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "bad_request"


def test_john_is_denied_by_legacy_app(client, as_john):
    resp = client.post(REFUND_PATH, json=_body(), headers={"Idempotency-Key": "k-john"})
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "forbidden"


def test_refund_unknown_order_404(client, as_mary):
    resp = client.post("/orders/999999/refunds", json=_body(), headers={"Idempotency-Key": "k-404"})
    assert resp.status_code == 404


def test_refund_requires_authentication(client):
    resp = client.post(REFUND_PATH, json=_body(), headers={"Idempotency-Key": "k-noauth"})
    assert resp.status_code == 401


def test_non_positive_amount_rejected(client, as_mary):
    resp = client.post(REFUND_PATH, json=_body(amount=0), headers={"Idempotency-Key": "k-zero"})
    assert resp.status_code == 422
