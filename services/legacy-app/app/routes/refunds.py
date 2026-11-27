# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Refund write endpoint — gated on the `refund` Cognito group, and idempotent."""

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import Principal, require_refund
from ..db import get_db
from ..models import Order, Refund
from ..schemas import RefundCreate, RefundOut

router = APIRouter(tags=["refunds"])


def _same_payload(existing: Refund, body: RefundCreate) -> bool:
    """Is this the same refund? Same amount and currency on the same order (the key is per order).

    The free-text reason is a note on the refund, not part of what it is: a repeat that words it
    differently is still the same refund, and replays the original, reason included.
    """
    return existing.amount == body.amount and existing.currency == body.currency


@router.post(
    "/orders/{order_id}/refunds",
    response_model=RefundOut,
    status_code=201,
    summary="Issue a refund (idempotent; requires refund capability)",
)
def create_refund(
    order_id: int,
    body: RefundCreate,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_refund),
) -> Refund:
    if not idempotency_key:
        raise HTTPException(
            status_code=400,
            detail={"code": "bad_request", "message": "Idempotency-Key header is required"},
        )

    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "Order not found"}
        )

    def _find_existing() -> Refund | None:
        return db.scalar(
            select(Refund).where(
                Refund.order_id == order_id, Refund.idempotency_key == idempotency_key
            )
        )

    existing = _find_existing()
    if existing is not None:
        if _same_payload(existing, body):
            response.status_code = 200  # idempotent replay returns the original result
            return existing
        raise HTTPException(
            status_code=409,
            detail={"code": "conflict", "message": "Idempotency-Key reused with different payload"},
        )

    refund = Refund(
        order_id=order_id,
        amount=body.amount,
        currency=body.currency,
        reason=body.reason,
        idempotency_key=idempotency_key,
        created_by=principal.username,
        status="issued",
    )
    db.add(refund)
    try:
        db.commit()
    except IntegrityError:
        # Concurrent request won the unique(order_id, idempotency_key) race.
        db.rollback()
        existing = _find_existing()
        if existing is not None and _same_payload(existing, body):
            response.status_code = 200
            return existing
        raise HTTPException(
            status_code=409,
            detail={"code": "conflict", "message": "Idempotency-Key reused with different payload"},
        ) from None
    db.refresh(refund)
    return refund
