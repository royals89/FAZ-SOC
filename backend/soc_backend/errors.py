"""Uniform error responses. Internal details never reach the client."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, InterfaceError, OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .logging_setup import correlation_id

log = logging.getLogger("soc.api")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, headers: dict | None = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers


def body(code: str, message: str, details=None, cid: str | None = None) -> dict:
    err = {"code": code, "message": message, "correlation_id": correlation_id.get() or cid}
    if details is not None:
        err["details"] = details
    return {"error": err}


def not_found(what: str = "resource") -> ApiError:
    return ApiError(404, "not_found", f"{what} not found")


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(request: Request, exc: ApiError):
        return JSONResponse(body(exc.code, exc.message), status_code=exc.status, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        details = [{"field": ".".join(str(p) for p in e["loc"] if p != "body"), "problem": e["msg"]} for e in exc.errors()]
        return JSONResponse(body("validation_error", "Request validation failed", details), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        msg = {404: "resource not found", 405: "method not allowed"}.get(exc.status_code, "request failed")
        return JSONResponse(body(code, msg), status_code=exc.status_code)

    @app.exception_handler(DataError)
    async def _data(request: Request, exc: DataError):
        # A value passed request validation but the database cannot store or compare it (a NUL byte in
        # text, a number out of range). That is the caller's input, not a server fault. The driver's
        # message can quote the value and the statement, so it is logged, never returned.
        log.warning("rejected value on %s %s: %s", request.method, request.url.path, type(exc.orig).__name__)
        return JSONResponse(body("invalid_input", "A value in the request cannot be processed",
                                 cid=getattr(request.state, "correlation_id", None)), status_code=400)

    @app.exception_handler(OperationalError)
    @app.exception_handler(InterfaceError)
    async def _database_down(request: Request, exc: Exception):
        # The database cannot be reached or dropped the connection (failover, restart, network).
        # 503 with Retry-After tells the interface and any proxy that this is temporary. The driver's
        # message names hosts and users, so it is logged and never returned.
        log.error("database unavailable on %s %s: %s", request.method, request.url.path, type(getattr(exc, "orig", exc)).__name__)
        return JSONResponse(body("database_unavailable", "The service is temporarily unavailable. Try again shortly.",
                                 cid=getattr(request.state, "correlation_id", None)),
                            status_code=503, headers={"Retry-After": "15"})

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.error("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        # This handler runs outside the request's context, so the id is taken from the request itself.
        return JSONResponse(body("internal_error", "Internal server error",
                                 cid=getattr(request.state, "correlation_id", None)), status_code=500)
