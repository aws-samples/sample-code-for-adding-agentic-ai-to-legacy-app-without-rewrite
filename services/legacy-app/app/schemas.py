# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Pydantic response/request schemas."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    kind: str
    description: str
    amount: Decimal
    currency: str


class CustomerOut(BaseModel):
    """The full customer record, as the legacy application has always returned it.

    This is deliberately more than any single caller needs. The legacy internal console rendered a
    customer header next to every order — name, email, phone, address — so the order endpoint was
    built to return the whole record in one round trip, and every caller since has inherited that
    shape. It was a reasonable design for one trusted first-party UI.

    It stops being reasonable when the caller is a model. See ``OrderOut.customer``.
    """

    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    email: str
    phone: str | None
    street_address: str | None


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    customer_id: uuid.UUID
    # The embedded customer record. Note that the agent's task — "is this order late, and should it
    # be refunded?" — needs none of the contact fields, but the endpoint returns them anyway, so
    # they land in the model's context and, via the Memory semantic strategy, in durable
    # cross-session storage. Narrowing this at the source would mean changing the legacy
    # application and every caller that depends on the current shape; the demo instead narrows it
    # in the Gateway's RESPONSE interceptor, which is the seam that already exists.
    customer: CustomerOut
    status: str
    total_amount: Decimal
    currency: str
    placed_at: datetime
    expected_delivery_at: datetime | None
    delivered_at: datetime | None
    items: list[OrderItemOut] = []


class ShipmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    order_id: int
    carrier: str
    tracking_number: str
    status: str
    shipped_at: datetime | None
    expected_at: datetime | None
    delivered_at: datetime | None


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    customer_id: uuid.UUID
    order_id: int | None
    subject: str
    body: str
    status: str
    created_at: datetime


class RefundCreate(BaseModel):
    amount: Decimal = Field(gt=0)
    currency: str = Field(default="USD", pattern="^[A-Z]{3}$")
    reason: str = Field(min_length=1, max_length=500)


class OrderPatch(BaseModel):
    """Partial order update — every field optional, whatever is set gets written.

    Contrast with ``RefundCreate`` directly above, which constrains all three of its fields. This
    model constrains nothing: no status enum, no amount ceiling, no currency pattern. That asymmetry
    is real and deliberate — see ``routes/order_admin.py`` for why it exists and what it costs.
    """

    status: str | None = None
    total_amount: Decimal | None = None
    currency: str | None = None
    expected_delivery_at: datetime | None = None
    delivered_at: datetime | None = None


class RefundOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    order_id: int
    amount: Decimal
    currency: str
    reason: str
    status: str
    created_by: str
    created_at: datetime
