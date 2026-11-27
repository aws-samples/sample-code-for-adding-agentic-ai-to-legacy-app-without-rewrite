# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Structured error responses: never leak stack traces or secrets."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

_STATUS_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "unprocessable_entity",
    500: "internal_error",
}


def _code_for(status: int) -> str:
    return _STATUS_CODES.get(status, "error")


def error_json(status: int, message: str, code: str | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code or _code_for(status), "message": message}},
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def _http_exc(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict) and "message" in detail:
            return error_json(exc.status_code, str(detail["message"]), detail.get("code"))
        return error_json(exc.status_code, str(detail))

    @app.exception_handler(RequestValidationError)
    async def _validation_exc(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return error_json(422, "Request validation failed")

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, _exc: Exception) -> JSONResponse:
        # Deliberately generic — no internals, no secrets in the response body.
        return error_json(500, "Internal server error")
