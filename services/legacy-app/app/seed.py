# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Idempotent demo seed data + reset for OrderDesk.

All rows use fixed primary keys and are applied with ``session.merge`` (upsert), so running the
seed repeatedly is safe and does not duplicate data. Timestamps are computed relative to "now" so
order 10473 stays visibly *late* every time the seed runs.

Entrypoints:
    python -m app.seed          # seed
    python -m app.seed reset    # clear demo refunds for 10473, then re-seed
"""

import logging
import sys
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete

from .db import get_session_factory
from .models import Customer, Order, OrderItem, Refund, Shipment, Ticket

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

DEMO_CUSTOMER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
DEMO_ORDER_ID = 10473
PRIOR_ORDER_ID = 10471

# Fixed ids so merge() is a stable upsert across runs.
_ITEM_PRODUCT = uuid.UUID("22222222-0000-0000-0000-000000000001")
_ITEM_SHIPPING = uuid.UUID("22222222-0000-0000-0000-000000000002")
_ITEM_PRIOR = uuid.UUID("22222222-0000-0000-0000-000000000003")
_SHIPMENT = uuid.UUID("33333333-0000-0000-0000-000000000001")
_TICKET_LATE = uuid.UUID("44444444-0000-0000-0000-000000000001")
_TICKET_DAMAGED = uuid.UUID("44444444-0000-0000-0000-000000000002")
_TICKET_PRIOR = uuid.UUID("44444444-0000-0000-0000-000000000003")


def seed() -> None:
    session = get_session_factory()()
    now = datetime.now(UTC)
    try:
        # Contact details use the AWS fictitious-content library: phone numbers from the reserved
        # 555-0100–555-0199 range and "Any Town" street addresses. These fields exist so the
        # Gateway's response interceptor (Step 2c) has real PII to remove — see ``CustomerOut``.
        session.merge(
            Customer(
                id=DEMO_CUSTOMER_ID,
                name="Martha Rivera",
                email="martha_rivera@example.com",
                phone="(206) 555-0142",
                street_address="123 Any Street, Any Town, USA",
            )
        )

        # The late order (demo focus): expected 3 days ago, not delivered.
        session.merge(
            Order(
                id=DEMO_ORDER_ID,
                customer_id=DEMO_CUSTOMER_ID,
                status="shipped",
                total_amount=91,
                currency="USD",
                placed_at=now - timedelta(days=9),
                expected_delivery_at=now - timedelta(days=3),
                delivered_at=None,
            )
        )
        session.merge(
            OrderItem(
                id=_ITEM_PRODUCT,
                order_id=DEMO_ORDER_ID,
                kind="product",
                description="Wireless noise-cancelling headphones",
                amount=79,
            )
        )
        session.merge(
            OrderItem(
                id=_ITEM_SHIPPING,
                order_id=DEMO_ORDER_ID,
                kind="shipping",
                description="Expedited shipping",
                amount=12,
            )
        )
        session.merge(
            Shipment(
                id=_SHIPMENT,
                order_id=DEMO_ORDER_ID,
                # Fictitious carrier. Real carrier names and tracking formats are deliberately
                # avoided: this data is shown in public demos.
                carrier="Example Corp Freight",
                tracking_number="MRDN4417302886",
                status="in_transit",
                shipped_at=now - timedelta(days=8),
                expected_at=now - timedelta(days=3),
                delivered_at=None,
            )
        )

        # A prior, delivered order for the same customer (realism).
        session.merge(
            Order(
                id=PRIOR_ORDER_ID,
                customer_id=DEMO_CUSTOMER_ID,
                status="delivered",
                total_amount=45,
                currency="USD",
                placed_at=now - timedelta(days=40),
                expected_delivery_at=now - timedelta(days=35),
                delivered_at=now - timedelta(days=34),
            )
        )
        session.merge(
            OrderItem(
                id=_ITEM_PRIOR,
                order_id=PRIOR_ORDER_ID,
                kind="product",
                description="USB-C charging cable (2-pack)",
                amount=45,
            )
        )

        # Prior support tickets so "has this customer complained before?" has substance.
        session.merge(
            Ticket(
                id=_TICKET_LATE,
                customer_id=DEMO_CUSTOMER_ID,
                order_id=DEMO_ORDER_ID,
                subject="Where is my order?",
                body="Order 10473 is past its expected delivery date.",
                status="open",
                created_at=now - timedelta(days=1),
            )
        )
        session.merge(
            Ticket(
                id=_TICKET_DAMAGED,
                customer_id=DEMO_CUSTOMER_ID,
                order_id=PRIOR_ORDER_ID,
                subject="Item arrived damaged",
                body="A previous order arrived with damaged packaging.",
                status="closed",
                created_at=now - timedelta(days=33),
            )
        )
        session.merge(
            Ticket(
                id=_TICKET_PRIOR,
                customer_id=DEMO_CUSTOMER_ID,
                order_id=None,
                subject="Billing question",
                body="Question about an expedited-shipping charge.",
                status="closed",
                created_at=now - timedelta(days=20),
            )
        )

        # ---- A realistic order desk: more customers & orders ------------------------------------
        # So the agent can't assume "the one order": several customers, multiple open/late orders,
        # and several orders carrying a shipping/expedited fee. Order 10473/Martha stays the demo
        # focus (its $12 expedited fee is unique). Fixed ids keep merge() an idempotent upsert.
        def _days(n: int) -> datetime:
            return now - timedelta(days=n)

        # key, uuid-suffix, name, email, phone, street address — names from the AWS
        # fictitious-people allowlist, phones from the reserved 555-01xx range.
        extra_customers = [
            (
                "saanvi",
                2,
                "Saanvi Sarkar",
                "saanvi_sarkar@example.com",
                "(206) 555-0118",
                "100 Main Street, Any Town, USA",
            ),
            (
                "mateo",
                3,
                "Mateo Jackson",
                "mateo_jackson@example.com",
                "(206) 555-0177",
                "42 Any Avenue, Any Town, USA",
            ),
            (
                "sofia",
                4,
                "Sofía Martínez",
                "sofia_martinez@example.com",
                "(206) 555-0135",
                "7 Main Street, Any Town, USA",
            ),
            (
                "diego",
                5,
                "Diego Ramirez",
                "diego_ramirez@example.com",
                "(206) 555-0163",
                "88 Any Road, Any Town, USA",
            ),
            (
                "akua",
                6,
                "Akua Mansa",
                "akua_mansa@example.com",
                "(206) 555-0109",
                "15 Any Lane, Any Town, USA",
            ),
        ]
        cust_id = {}
        for key, sfx, name, email, phone, street in extra_customers:
            cid = uuid.UUID(f"11111111-0000-0000-0000-0000000000{sfx:02d}")
            cust_id[key] = cid
            session.merge(
                Customer(id=cid, name=name, email=email, phone=phone, street_address=street)
            )

        # order_id, customer, status, total, placed_ago, expected_ago (neg=future), delivered_ago
        extra_orders = [
            (10468, "saanvi", "delivered", 120, 12, 7, 6),
            (10469, "mateo", "shipped", 74, 3, -2, None),
            (10472, "sofia", "processing", 210, 1, -5, None),
            (10475, "diego", "shipped", 42, 10, 2, None),  # late, undelivered
            (10476, "akua", "delivered", 95, 6, 3, 2),
            (10480, "saanvi", "cancelled", 49, 8, 3, None),
            (10482, "mateo", "shipped", 410, 2, -3, None),
            (10488, "sofia", "delivered", 117, 15, 10, 9),
            (10490, "diego", "shipped", 285, 9, 1, None),  # late, undelivered
            (10495, "akua", "processing", 15, 0, -6, None),
        ]
        for oid, cust, status, total, placed, expected, delivered in extra_orders:
            session.merge(
                Order(
                    id=oid,
                    customer_id=cust_id[cust],
                    status=status,
                    total_amount=total,
                    currency="USD",
                    placed_at=_days(placed),
                    expected_delivery_at=_days(expected),
                    delivered_at=None if delivered is None else _days(delivered),
                )
            )

        # suffix, order_id, kind, description, amount  (suffix -> item uuid ...0000000000{NN})
        extra_items = [
            (10, 10468, "product", "4K webcam", 120),
            (11, 10468, "shipping", "Standard shipping", 0),
            (12, 10469, "product", "Mechanical keyboard", 59),
            (13, 10469, "shipping", "Expedited shipping", 15),
            (14, 10472, "product", "Standing desk", 210),
            (15, 10475, "product", "Ergonomic office chair", 34),
            (16, 10475, "shipping", "Standard shipping", 8),
            (17, 10476, "product", "Bluetooth speaker", 75),
            (18, 10476, "shipping", "Expedited shipping", 20),
            (19, 10480, "product", "Monitor arm", 49),
            (20, 10482, "product", "Laptop docking hub", 410),
            (21, 10482, "shipping", "Standard shipping", 0),
            (22, 10488, "product", "LED desk lamp", 99),
            (23, 10488, "shipping", "Expedited shipping", 18),
            (24, 10490, "product", "Thunderbolt dock", 260),
            (25, 10490, "shipping", "Expedited shipping", 25),
            (26, 10495, "product", "Cable organizer (3-pack)", 15),
        ]
        for suffix, oid, kind, desc, amount in extra_items:
            session.merge(
                OrderItem(
                    id=uuid.UUID(f"22222222-0000-0000-0000-0000000000{suffix:02d}"),
                    order_id=oid,
                    kind=kind,
                    description=desc,
                    amount=amount,
                )
            )

        # suffix, order_id, carrier, tracking, status, shipped_ago, expected_ago, delivered_ago|None
        # Carriers are fictitious (see the note on order 10473's shipment). Three of them, so
        # "which carrier?" is a real question rather than one with a single possible answer.
        extra_shipments = [
            (2, 10469, "Example Corp Freight", "MRDN4417309912", "in_transit", 2, -2, None),
            (3, 10475, "Cascade Parcel", "CPCL8820147715", "in_transit", 9, 2, None),
            (4, 10482, "Example Corp Freight", "MRDN4417315574", "in_transit", 1, -3, None),
            (5, 10490, "Harbourline Logistics", "HBLN3390668421", "in_transit", 8, 1, None),
        ]
        for suffix, oid, carrier, tracking, status, shipped, expected, delivered in extra_shipments:
            session.merge(
                Shipment(
                    id=uuid.UUID(f"33333333-0000-0000-0000-0000000000{suffix:02d}"),
                    order_id=oid,
                    carrier=carrier,
                    tracking_number=tracking,
                    status=status,
                    shipped_at=_days(shipped),
                    expected_at=_days(expected),
                    delivered_at=None if delivered is None else _days(delivered),
                )
            )

        # suffix, customer, order_id, subject, body, status (not Martha — keep her count fixed)
        extra_tickets = [
            (
                4,
                "diego",
                10475,
                "Where is my order?",
                "Order 10475 is past its expected delivery date.",
                "open",
            ),
            (
                5,
                "mateo",
                10469,
                "Change delivery address",
                "Can I reroute order 10469 before it ships out?",
                "open",
            ),
            (
                6,
                "sofia",
                10488,
                "Refund for expedited shipping",
                "Expedited shipping on 10488 was late — can that fee be refunded?",
                "closed",
            ),
        ]
        for suffix, cust, oid, subject, bodytext, status in extra_tickets:
            session.merge(
                Ticket(
                    id=uuid.UUID(f"44444444-0000-0000-0000-0000000000{suffix:02d}"),
                    customer_id=cust_id[cust],
                    order_id=oid,
                    subject=subject,
                    body=bodytext,
                    status=status,
                    created_at=_days(3),
                )
            )

        session.commit()
        logger.info("Seed complete (order %s is late; customer has prior tickets)", DEMO_ORDER_ID)
    finally:
        session.close()


def reset() -> None:
    """Clear demo-run side effects (refunds for 10473) and restore base state."""
    session = get_session_factory()()
    try:
        session.execute(delete(Refund).where(Refund.order_id == DEMO_ORDER_ID))
        session.commit()
        logger.info("Reset: cleared refunds for order %s", DEMO_ORDER_ID)
    finally:
        session.close()
    seed()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "reset":
        reset()
    else:
        seed()
