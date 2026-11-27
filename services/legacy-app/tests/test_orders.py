# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
from datetime import UTC, datetime

from tests.conftest import TEST_ORDER_ID


def test_get_order_returns_details_with_shipping_item(client, as_mary):
    resp = client.get(f"/orders/{TEST_ORDER_ID}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == TEST_ORDER_ID
    assert body["status"] == "shipped"
    kinds = {(i["kind"], i["description"]): i["amount"] for i in body["items"]}
    assert ("shipping", "Expedited shipping") in kinds
    assert float(kinds[("shipping", "Expedited shipping")]) == 12.0


def test_get_order_is_late(client, as_mary):
    body = client.get(f"/orders/{TEST_ORDER_ID}").json()
    # expected delivery is in the past and not yet delivered => late
    assert body["delivered_at"] is None
    expected = datetime.fromisoformat(body["expected_delivery_at"])
    if expected.tzinfo is None:
        # SQLite hands a timezone-aware column back naive; the value it holds is UTC.
        expected = expected.replace(tzinfo=UTC)
    assert expected < datetime.now(UTC)


def test_unknown_order_returns_structured_404(client, as_mary):
    resp = client.get("/orders/999999")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


def test_requires_authentication(client):
    resp = client.get(f"/orders/{TEST_ORDER_ID}")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


def test_get_shipment(client, as_mary):
    resp = client.get(f"/orders/{TEST_ORDER_ID}/shipment")
    assert resp.status_code == 200
    body = resp.json()
    assert body["carrier"] == "Example Corp Freight"
    assert body["status"] == "in_transit"


def test_get_order_embeds_the_full_customer_record(client, as_mary):
    """Pins the legacy application's over-broad response shape.

    This is the *starting* state the session pushes against, not a bug to fix here: the order
    endpoint returns the whole customer record — including contact details the caller's task never
    needs — because the legacy internal console rendered them. The Gateway RESPONSE interceptor is
    what narrows this before it reaches the model. If someone "tidies up" the schema at the source,
    this test fails and the demo's premise is gone, so the assertion is deliberate.
    """
    body = client.get(f"/orders/{TEST_ORDER_ID}").json()
    customer = body["customer"]
    assert customer["name"] == "Martha Rivera"
    # The fields the agent has no task-based need for, and which must not reach the model.
    assert customer["email"] == "martha_rivera@example.com"
    assert customer["phone"] == "(206) 555-0142"
    assert customer["street_address"] == "123 Any Street, Any Town, USA"
