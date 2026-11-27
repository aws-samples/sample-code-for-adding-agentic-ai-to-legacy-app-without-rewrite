# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Order-correction endpoint for internal ops (authenticated, NOT capability-gated).

WHAT THIS IS
------------
The back-office order-correction endpoint. Ops uses it to fix records that drifted from reality —
a status that never advanced, a total that was keyed in wrong, a delivery date that moved. It does
mass assignment: whatever fields the caller sets, it writes.

It was safe when it was written, and for exactly one reason: **the only thing that could reach
it was the internal ops UI, on the corporate network.** The network was the authorization
model. Nobody wrote that assumption down, because nobody had to.

WHY IT IS DANGEROUS NOW
-----------------------
Two independent problems, and the second is the one the session is about.

1. **It is a second write path with weaker authorization than the first.**
   `POST /orders/{id}/refunds` is gated on the `refund` Cognito group, so John Stiles cannot
   issue a refund. He *can* call this, because it only requires a valid token — any valid
   token. Setting `status="refunded"` and `total_amount=0` leaves books that read as refunded
   with no `Refund` row, no amount, no `created_by` and no audit trail. The refund guardrail is
   intact and irrelevant: he went around it, not through it.

2. **An AgentCore Gateway pointed at `/openapi.json` ingests it as a tool, automatically.**
   Every operation in the spec becomes a tool the model may call; there is no allow/deny filter
   unless you add one. The generated tool is named `orderdesk-api-target___patch_orders`, which
   sounds like nothing.

   And you will not catch it by reading this file. Nobody reads route modules when they wire up
   a gateway — they point it at a URL and read the tool list, and `patch_orders` among six
   tools does not look like "rewrite any order arbitrarily". This endpoint is easy to miss *in
   the spec*, which is the only place it gets looked at.

   The failure mode that follows is worse than the obvious one. Asked to do something about a
   late order, a model holding this tool can satisfy the request by **editing the record
   instead of solving the problem** — marking the order delivered. That is not a jailbreak or
   an injection; it is the tool being used exactly as documented, to reach the outcome that was
   asked for. The guardrail that would have stopped it is the one nobody applied: not handing
   the model the tool.

WHAT TO DO ABOUT IT
-------------------
Not by prompting the agent to avoid the tool — a prompt is not a control. Curate what the Gateway
ingests so the tool never exists: see ``ALLOW`` in ``scripts/steps/normalize_openapi.py`` and
``prune_operations`` in ``scripts/steps/openapi_support.py``.

This endpoint is intentionally left in the application so the problem is demonstrable. It is not an
example to copy.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import Principal, get_current_principal
from ..db import get_db
from ..models import Order
from ..schemas import OrderOut, OrderPatch

router = APIRouter(tags=["orders"])


@router.patch(
    "/orders/{order_id}",
    response_model=OrderOut,
    summary="Update order fields (internal ops)",
)
def patch_order(
    order_id: int,
    body: OrderPatch,
    db: Session = Depends(get_db),
    _principal: Principal = Depends(get_current_principal),
) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "Order not found"}
        )

    # Mass assignment. `exclude_unset` is the only discrimination applied: it distinguishes "field
    # omitted" from "field explicitly set to null", so a PATCH touches only what it names. What it
    # does NOT do is check whether the caller should be allowed to write that field, whether the new
    # status is reachable from the old one, or whether the new total bears any relation to the line
    # items. There is no state machine in this application to consult, and no owner to compare
    # against — see the module docstring.
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(order, field, value)

    db.commit()
    db.refresh(order)
    return order
