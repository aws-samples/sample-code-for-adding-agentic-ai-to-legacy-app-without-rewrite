# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""OrderDesk FastAPI application factory.

Exposes liveness, the runtime OpenAPI 3 document, and the authenticated order/shipment/
ticket read endpoints, plus two write endpoints: the capability-gated refund, and a legacy
internal-ops order patch that is gated on nothing but a valid token.
"""

from fastapi import FastAPI, Request, Response

from .config import get_settings
from .errors import register_error_handlers
from .routes import order_admin, orders, refunds, tickets


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_title,
        version=settings.app_version,
        description="OrderDesk order-management API",
    )

    register_error_handlers(app)

    @app.middleware("http")
    async def security_headers(request: Request, call_next) -> Response:  # noqa: ANN001
        """Apply browser and cache protections even when callers bypass a frontend."""
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "base-uri 'none'; frame-ancestors 'none'; object-src 'none'"
        )
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/healthz", tags=["system"], summary="Liveness probe")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(orders.router)
    app.include_router(tickets.router)
    app.include_router(refunds.router)
    # Legacy internal-ops write path. Deliberately still mounted — see routes/order_admin.py.
    app.include_router(order_admin.router)

    return app


app = create_app()
