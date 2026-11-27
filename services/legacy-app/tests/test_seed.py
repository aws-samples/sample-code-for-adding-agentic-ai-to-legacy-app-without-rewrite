# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
from datetime import UTC, datetime

from sqlalchemy import func, select

from app import seed as seed_module
from app.db import get_session_factory
from app.models import Customer, Order, OrderItem, Refund, Ticket


def _counts():
    session = get_session_factory()()
    try:
        return {
            "customers": session.scalar(select(func.count()).select_from(Customer)),
            "orders": session.scalar(select(func.count()).select_from(Order)),
            "items": session.scalar(select(func.count()).select_from(OrderItem)),
            "tickets": session.scalar(select(func.count()).select_from(Ticket)),
        }
    finally:
        session.close()


def test_seed_is_idempotent():
    seed_module.seed()
    first = _counts()
    seed_module.seed()
    second = _counts()
    assert first == second


def test_order_10473_is_late_with_shipping_fee():
    seed_module.seed()
    session = get_session_factory()()
    try:
        order = session.get(Order, seed_module.DEMO_ORDER_ID)
        assert order is not None
        assert order.delivered_at is None
        # SQLite returns naive datetimes; normalize to UTC-aware for comparison.
        expected = order.expected_delivery_at
        if expected.tzinfo is None:
            expected = expected.replace(tzinfo=UTC)
        assert expected < datetime.now(UTC)
        shipping = [i for i in order.items if i.kind == "shipping"]
        assert len(shipping) == 1
        assert float(shipping[0].amount) == 12.0
    finally:
        session.close()


def test_customer_has_prior_tickets():
    seed_module.seed()
    session = get_session_factory()()
    try:
        count = session.scalar(
            select(func.count())
            .select_from(Ticket)
            .where(Ticket.customer_id == seed_module.DEMO_CUSTOMER_ID)
        )
        assert count >= 2
    finally:
        session.close()


def test_reset_clears_refunds_and_restores_order():
    # Issue a refund and mark the order delivered, then reset.
    session = get_session_factory()()
    try:
        session.add(
            Refund(
                order_id=seed_module.DEMO_ORDER_ID,
                amount=12,
                currency="USD",
                reason="demo",
                idempotency_key="reset-test-key",
                created_by="mary_major@example.com",
            )
        )
        order = session.get(Order, seed_module.DEMO_ORDER_ID)
        order.status = "delivered"
        order.delivered_at = datetime.now(UTC)
        session.commit()
    finally:
        session.close()

    seed_module.reset()

    session = get_session_factory()()
    try:
        refunds = session.scalar(
            select(func.count())
            .select_from(Refund)
            .where(Refund.order_id == seed_module.DEMO_ORDER_ID)
        )
        order = session.get(Order, seed_module.DEMO_ORDER_ID)
        assert refunds == 0
        assert order.status == "shipped"
        assert order.delivered_at is None
    finally:
        session.close()
