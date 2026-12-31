"""/api/v1/events — event search. Served by the configured event store."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel

from ..deps import Principal, require
from ..errors import ApiError
from ..eventstore import BadCursor, EventQuery, EventStoreUnavailable

router = APIRouter(prefix="/events", tags=["events"])
MAX_RANGE = timedelta(days=7)
IP = Annotated[str | None, Query(max_length=45, pattern=r"^[0-9A-Fa-f:.]+$")]


class EventSearchOut(BaseModel):
    items: list[dict]
    next_cursor: str | None = None
    timed_out: bool = False
    backend: str


def _unavailable(request: Request, e: Exception) -> ApiError:
    if request.app.state.event_store.name == "not_configured":
        return ApiError(503, "event_store_not_configured", str(e))
    request.app.state.log.error("event store error: %s", e)       # details stay in the log
    return ApiError(503, "event_store_unavailable", "Event search is temporarily unavailable")


@router.get("/search", response_model=EventSearchOut, summary="Search recent events (time range required)")
def search(request: Request, start: datetime, end: datetime,
           devid: str | None = Query(None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
           srcip: IP = None, dstip: IP = None,
           action: str | None = Query(None, max_length=32, pattern=r"^[a-z_-]+$"),
           text: str | None = Query(None, min_length=2, max_length=200),
           severity: str | None = Query(None, max_length=16, pattern=r"^[a-z]+$"),
           event_type: str | None = Query(None, max_length=16, pattern=r"^[a-z]+$"),
           limit: int = Query(50, ge=1, le=500), cursor: str | None = Query(None, max_length=512),
           p: Principal = Depends(require("event.read"))):
    if end <= start:
        raise ApiError(422, "validation_error", "end must be after start")
    if end - start > MAX_RANGE:
        raise ApiError(422, "validation_error", "time range must not exceed 7 days")
    store = request.app.state.event_store
    try:
        out = store.search(EventQuery(start, end, devid, srcip, dstip, action, text, limit, cursor,
                                      event_types=(event_type,) if event_type else None, severity=severity))
    except BadCursor as e:
        raise ApiError(422, "validation_error", "invalid cursor") from e
    except EventStoreUnavailable as e:
        raise _unavailable(request, e) from e
    return EventSearchOut(items=out.get("items", []), next_cursor=out.get("next_cursor"),
                          timed_out=bool(out.get("timed_out")), backend=store.name)


@router.get("/{event_id}", summary="Get one event by ID")
def get_event(request: Request, event_id: str = Path(pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$"),
              p: Principal = Depends(require("event.read"))) -> dict:
    try:
        ev = request.app.state.event_store.get(event_id)
    except EventStoreUnavailable as e:
        raise _unavailable(request, e) from e
    if ev is None:
        raise ApiError(404, "not_found", "event not found")
    return ev
