# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Support ticket read endpoint (any support rep)."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import Principal, require_support_rep
from ..db import get_db
from ..models import Ticket
from ..schemas import TicketOut

router = APIRouter(tags=["tickets"])


@router.get("/tickets", response_model=list[TicketOut], summary="List prior tickets for a customer")
def list_tickets(
    customerId: uuid.UUID = Query(..., description="Customer id to list tickets for"),
    db: Session = Depends(get_db),
    _principal: Principal = Depends(require_support_rep),
) -> list[Ticket]:
    stmt = select(Ticket).where(Ticket.customer_id == customerId).order_by(Ticket.created_at.desc())
    return list(db.scalars(stmt).all())
