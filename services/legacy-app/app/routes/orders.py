# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Order and shipment read endpoints (any support rep)."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import Principal, require_support_rep
from ..db import get_db
from ..models import Order, Shipment
from ..schemas import OrderOut, ShipmentOut

router = APIRouter(tags=["orders"])


@router.get("/orders/{order_id}", response_model=OrderOut, summary="Get order details")
def get_order(
    order_id: int,
    db: Session = Depends(get_db),
    _principal: Principal = Depends(require_support_rep),
) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "Order not found"}
        )
    return order


@router.get(
    "/orders/{order_id}/shipment",
    response_model=ShipmentOut,
    summary="Get shipment / tracking status",
)
def get_shipment(
    order_id: int,
    db: Session = Depends(get_db),
    _principal: Principal = Depends(require_support_rep),
) -> Shipment:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "Order not found"}
        )
    if order.shipment is None:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "No shipment for order"}
        )
    return order.shipment
