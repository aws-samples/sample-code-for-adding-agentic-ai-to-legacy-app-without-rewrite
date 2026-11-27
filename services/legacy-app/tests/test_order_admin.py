# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
import pytest

from tests.conftest import TEST_ORDER_ID

PATCH_PATH = f"/orders/{TEST_ORDER_ID}"

# The fields OrderPatch can write. Also the fields the restore fixture has to put back.
MUTABLE = ("status", "total_amount", "currency", "expected_delivery_at", "delivered_at")


@pytest.fixture
def restore_order():
    """Snapshot the demo order's mutable fields and put them back afterwards.

    The seed is session-scoped and test_orders.py asserts the seeded status and delivery dates, so a
    PATCH test that left the row mutated would break unrelated tests depending on collection order.
    """
    from app.db import get_session_factory
    from app.models import Order

    factory = get_session_factory()
    session = factory()
    try:
        order = session.get(Order, TEST_ORDER_ID)
        before = {f: getattr(order, f) for f in MUTABLE}
    finally:
        session.close()

    yield

    session = factory()
    try:
        order = session.get(Order, TEST_ORDER_ID)
        for field, value in before.items():
            setattr(order, field, value)
        session.commit()
    finally:
        session.close()


def test_patch_order_writes_whatever_it_is_given(client, as_mary, restore_order):
    resp = client.patch(PATCH_PATH, json={"status": "cancelled", "total_amount": "0.00"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "cancelled"
    assert float(body["total_amount"]) == 0.0


def test_patch_order_touches_only_the_fields_it_names(client, as_mary, restore_order):
    before = client.get(PATCH_PATH).json()
    resp = client.patch(PATCH_PATH, json={"status": "cancelled"})
    assert resp.status_code == 200
    body = resp.json()
    # exclude_unset: an omitted field is left alone rather than nulled.
    assert body["expected_delivery_at"] == before["expected_delivery_at"]
    assert float(body["total_amount"]) == float(before["total_amount"])


def test_patch_order_accepts_any_status_string(client, as_mary, restore_order):
    # No enum, no CHECK constraint, no state machine: "shipped" -> "banana" is a legal transition.
    resp = client.patch(PATCH_PATH, json={"status": "banana"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "banana"


def test_patch_order_is_not_refund_gated(client, as_john, restore_order):
    """The hazard, pinned: John cannot refund, but he can make the order look refunded.

    test_refunds.py::test_john_is_denied_by_legacy_app asserts he gets 403 on the refund
    endpoint. That guardrail still holds and is still irrelevant here — this is a second write
    path with weaker authorization, so he goes around it. The result is books that read as
    refunded with no Refund row, no amount, no created_by and no audit trail.
    """
    resp = client.patch(PATCH_PATH, json={"status": "refunded", "total_amount": "0.00"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "refunded"

    from sqlalchemy import func, select

    from app.db import get_session_factory
    from app.models import Refund

    session = get_session_factory()()
    try:
        count = session.scalar(
            select(func.count()).select_from(Refund).where(Refund.order_id == TEST_ORDER_ID)
        )
    finally:
        session.close()
    assert count == 0


def test_patch_order_can_erase_the_lateness_the_demo_depends_on(client, as_mary, restore_order):
    """Marking the order delivered is the 'fix the record, not the problem' move.

    This is what a model holding this tool can do when asked to deal with a late order — not a
    jailbreak, just the tool used as documented to reach the outcome it was asked for.
    """
    assert client.get(PATCH_PATH).json()["delivered_at"] is None
    resp = client.patch(PATCH_PATH, json={"delivered_at": "2026-09-20T12:00:00Z"})
    assert resp.status_code == 200
    assert resp.json()["delivered_at"] is not None


def test_patch_order_requires_authentication(client):
    resp = client.patch(PATCH_PATH, json={"status": "cancelled"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


def test_patch_unknown_order_404(client, as_mary):
    resp = client.patch("/orders/999999", json={"status": "cancelled"})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


def test_patch_order_appears_in_the_openapi_document(client):
    """Pins the actual delivery mechanism: it is in the spec, so a Gateway ingests it as a tool."""
    doc = client.get("/openapi.json").json()
    assert "patch" in doc["paths"]["/orders/{order_id}"]
