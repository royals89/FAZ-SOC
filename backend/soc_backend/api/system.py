"""/api/v1/health and /api/v1/stream."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select, text
from starlette.concurrency import run_in_threadpool

from ..deps import Principal, load_access, require
from ..errors import ApiError
from ..models import Incident, User, UserSession
from ..security import sessions

router = APIRouter(tags=["system"])
EXPECTED_SCHEMA_REVISION = "0005"


def _db_status(request: Request) -> dict:
    started = time.perf_counter()
    try:
        with request.app.state.session_factory() as db:
            rev = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
        return {"ok": rev == EXPECTED_SCHEMA_REVISION, "schema_revision": rev,
                "expected_schema_revision": EXPECTED_SCHEMA_REVISION,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1)}
    except Exception as e:  # reported as unhealthy; details stay in the log
        request.app.state.log.error("health check: database unavailable: %s", e)
        return {"ok": False, "schema_revision": None, "expected_schema_revision": EXPECTED_SCHEMA_REVISION,
                "latency_ms": None}


@router.get("/health", summary="Liveness and database reachability (no authentication, no details)")
def health(request: Request):
    ok = _db_status(request)["ok"]
    return JSONResponse({"status": "ok" if ok else "unavailable"}, status_code=200 if ok else 503)


def _ai_status(request: Request) -> dict:
    """Queue state as the database sees it. It says nothing about whether the model answers well."""
    if not request.app.state.settings.ai_enabled:
        return {"ok": False, "detail": "not enabled (SOC_AI_ENABLED is not set)"}
    try:
        with request.app.state.session_factory() as db:
            queued, running, oldest, last_done = db.execute(text(
                "SELECT count(*) FILTER (WHERE status = 'queued'), count(*) FILTER (WHERE status = 'running'), "
                "EXTRACT(EPOCH FROM now() - min(created_at) FILTER (WHERE status = 'queued')), "
                "max(completed_at) FILTER (WHERE status = 'completed') FROM ai_investigations")).one()
    except Exception:
        return {"ok": False, "detail": "queue state unavailable"}
    waiting = int(oldest or 0)
    return {"ok": waiting < 1800, "detail": "ok" if waiting < 1800 else "requests have been waiting for over 30 minutes",
            "queued": queued, "running": running, "oldest_queued_seconds": waiting,
            "last_completed_at": last_done.isoformat() if last_done else None}


def _report_status(request: Request) -> dict:
    """The report worker writes a heartbeat at every scheduler tick (every 5 minutes)."""
    if not request.app.state.settings.reports_enabled:
        return {"ok": False, "detail": "not enabled (SOC_REPORTS_ENABLED is not set)"}
    try:
        with request.app.state.session_factory() as db:
            age, queued, failed_24h, last_done = db.execute(text(
                "SELECT (SELECT EXTRACT(EPOCH FROM now() - beat_at) FROM worker_heartbeats WHERE worker = 'report-worker'), "
                "count(*) FILTER (WHERE status IN ('queued', 'running')), "
                "count(*) FILTER (WHERE status = 'failed' AND completed_at > now() - interval '24 hours'), "
                "max(completed_at) FILTER (WHERE status = 'completed') FROM reports")).one()
    except Exception:
        return {"ok": False, "detail": "report state unavailable"}
    if age is None:
        return {"ok": False, "detail": "the report worker has never reported in"}
    ok = age < 1200
    return {"ok": ok, "detail": "ok" if ok else "no heartbeat from the report worker for over 20 minutes",
            "heartbeat_age_seconds": int(age), "queued": queued, "failed_24h": failed_24h,
            "last_completed_at": last_done.isoformat() if last_done else None}


@router.get("/health/metrics", summary="Infrastructure metrics from CloudWatch")
async def health_metrics(request: Request, p: Principal = Depends(require("dashboard.read"))):
    source = request.app.state.platform_metrics
    if source is None:
        raise ApiError(503, "metrics_not_configured", "Infrastructure metrics are not configured (SOC_MONITORED_RESOURCES)")
    try:
        return await run_in_threadpool(source.snapshot)
    except Exception as e:
        request.app.state.log.warning("CloudWatch read failed: %s", type(e).__name__)
        raise ApiError(503, "metrics_unavailable", "CloudWatch could not be read") from e


@router.get("/health/details", summary="Component status")
def health_details(request: Request, p: Principal = Depends(require("dashboard.read"))):
    app_state = request.app.state
    ev_ok, ev_detail = app_state.event_store.healthy()
    return {
        "version": request.app.version,
        "database": _db_status(request),
        "identity_provider": {"configured": app_state.oidc is not None},
        "event_store": {"ok": ev_ok, "detail": ev_detail},
        "ai_investigation": _ai_status(request),
        "report_worker": _report_status(request),
        "stream_clients": app_state.stream_clients,
    }


def _poll(factory, after: datetime, limit: int = 200) -> list[dict]:
    with factory() as db:
        rows = db.execute(select(Incident.id, Incident.reference, Incident.status, Incident.severity, Incident.title,
                                 Incident.version, Incident.updated_at)
                          .where(Incident.updated_at > after).order_by(Incident.updated_at).limit(limit)).all()
    return [{"id": str(r.id), "reference": r.reference, "status": r.status, "severity": r.severity, "title": r.title,
             "version": r.version, "updated_at": r.updated_at.isoformat()} for r in rows]


def _still_allowed(factory, session_id) -> bool:
    """True while the session exists and is not revoked, its user is active and may still read incidents.
    Idle expiry is not checked here: an open stream counts as activity until the absolute limit."""
    with factory() as db:
        s = db.get(UserSession, session_id)
        if s is None or s.revoked_at is not None:
            return False
        user = db.get(User, s.user_id)
        return bool(user and user.is_active and "incident.read" in load_access(db, user.id)[1])


@router.get("/stream", summary="Server-sent events: incident created/updated notifications",
            response_class=StreamingResponse)
async def stream(request: Request, last_event_id: str | None = Header(None, max_length=64),
                 p: Principal = Depends(require("incident.read"))):
    app_state = request.app.state
    settings = app_state.settings
    if app_state.stream_clients >= settings.max_stream_clients:
        raise ApiError(503, "stream_capacity", "Too many live connections", headers={"Retry-After": "30"})
    cursor = sessions.now()
    if last_event_id:
        try:
            resume = datetime.fromisoformat(last_event_id)
            if resume.tzinfo is None:               # a value without a time zone is read as UTC, never a 500
                resume = resume.replace(tzinfo=timezone.utc)
            # Resume after a reconnect, but never replay more than an hour or anything from the future.
            cursor = min(max(resume, cursor - timedelta(hours=1)), cursor)
        except (ValueError, OverflowError):
            pass
    session_end = p.session.absolute_expires_at
    session_id = p.session.token_hash
    factory = app_state.session_factory

    async def gen():
        nonlocal cursor
        app_state.stream_clients += 1
        try:
            yield "retry: 5000\n\n"
            last_beat = last_check = time.monotonic()
            while not await request.is_disconnected():
                if sessions.now() >= session_end:
                    yield "event: session_expired\ndata: {}\n\n"
                    return
                # An open stream must not outlive the session: sign-out, a disabled user or a removed role end it.
                if time.monotonic() - last_check >= settings.stream_recheck_seconds:
                    last_check = time.monotonic()
                    if not await run_in_threadpool(_still_allowed, factory, session_id):
                        yield "event: session_expired\ndata: {}\n\n"
                        return
                for item in await run_in_threadpool(_poll, factory, cursor):
                    cursor = datetime.fromisoformat(item["updated_at"])
                    yield f"id: {item['updated_at']}\nevent: incident\ndata: {json.dumps(item)}\n\n"
                if time.monotonic() - last_beat >= 15:
                    yield ": keep-alive\n\n"
                    last_beat = time.monotonic()
                await asyncio.sleep(settings.stream_poll_seconds)
        finally:
            app_state.stream_clients -= 1

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
