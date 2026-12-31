"""/api/v1/dashboard — summaries computed from PostgreSQL records."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..deps import Principal, DB, require
from ..models import (INCIDENT_STATUSES, SEVERITIES, AiInvestigation, DetectionResult, Firewall, FortiAnalyzerInstance, Incident,
                      IncidentAssignment, IncidentDecision, Site)
from ..security import sessions

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
OPEN = [s for s in INCIDENT_STATUSES if s != "closed"]


class SummaryOut(BaseModel):
    generated_at: str
    incidents_by_status: dict[str, int]
    open_incidents_by_severity: dict[str, int]
    open_incidents_unassigned: int
    incidents_created_24h: int
    incidents_created_7d: int
    decisions_pending_review: int
    detections_24h: int
    firewalls_total: int
    firewalls_active: int
    firewalls_seen_24h: int
    fortianalyzers_active: int
    event_metrics: dict | None = None
    event_metrics_status: str
    ai_investigations_24h: dict[str, int] = {}


class TrendPoint(BaseModel):
    day: date
    created: int
    closed: int


@router.get("/summary", response_model=SummaryOut, summary="Current operational summary")
def summary(request: Request, p: Principal = Depends(require("dashboard.read")), db: Session = DB):
    now = sessions.now()
    by_status = dict.fromkeys(INCIDENT_STATUSES, 0)
    by_status.update(dict(db.execute(select(Incident.status, func.count()).group_by(Incident.status)).all()))
    by_sev = dict.fromkeys(SEVERITIES, 0)
    by_sev.update(dict(db.execute(select(Incident.severity, func.count()).where(Incident.status.in_(OPEN))
                                  .group_by(Incident.severity)).all()))
    assigned = select(IncidentAssignment.incident_id).where(IncidentAssignment.unassigned_at.is_(None))

    def count(stmt) -> int:
        return db.scalar(stmt) or 0

    ok, detail = request.app.state.event_store.healthy()
    metrics = request.app.state.event_store.metrics(now) if ok else None
    if metrics and metrics.get("by_device"):
        # Names and sites come from the inventory. A firewall that is not in the inventory keeps its
        # serial number and no site: nothing is guessed.
        known = {f.devid: f for f in db.scalars(select(Firewall).where(Firewall.devid.in_(list(metrics["by_device"])))).all()}
        sites = {s.id: s for s in db.scalars(select(Site).where(Site.id.in_(
            [f.site_id for f in known.values() if f.site_id]))).all()} if known else {}
        top, by_site = [], {}
        for devid, n in metrics["by_device"].items():
            fw = known.get(devid)
            site = sites.get(fw.site_id) if fw and fw.site_id else None
            top.append({"devid": devid, "name": fw.name if fw else None, "firewall_id": str(fw.id) if fw else None,
                        "site_code": site.code if site else None, "events": n})
            if site:
                by_site[site.code] = by_site.get(site.code, 0) + n
        metrics["top_firewalls"] = top
        metrics["top_sites"] = [{"site_code": k, "events": v} for k, v in sorted(by_site.items(), key=lambda kv: -kv[1])]
    ai = dict(db.execute(select(AiInvestigation.status, func.count())
                         .where(AiInvestigation.created_at >= now - timedelta(hours=24))
                         .group_by(AiInvestigation.status)).all())
    return SummaryOut(
        generated_at=now.isoformat(), incidents_by_status=by_status, open_incidents_by_severity=by_sev,
        open_incidents_unassigned=count(select(func.count()).select_from(Incident).where(
            Incident.status.in_(OPEN), Incident.id.not_in(assigned))),
        incidents_created_24h=count(select(func.count()).select_from(Incident).where(
            Incident.created_at >= now - timedelta(hours=24))),
        incidents_created_7d=count(select(func.count()).select_from(Incident).where(
            Incident.created_at >= now - timedelta(days=7))),
        decisions_pending_review=count(select(func.count()).select_from(IncidentDecision).where(
            IncidentDecision.status == "pending")),
        detections_24h=count(select(func.count()).select_from(DetectionResult).where(
            DetectionResult.matched_at >= now - timedelta(hours=24))),
        firewalls_total=count(select(func.count()).select_from(Firewall)),
        firewalls_active=count(select(func.count()).select_from(Firewall).where(Firewall.is_active)),
        firewalls_seen_24h=count(select(func.count()).select_from(Firewall).where(
            Firewall.last_seen_at >= now - timedelta(hours=24))),
        fortianalyzers_active=count(select(func.count()).select_from(FortiAnalyzerInstance).where(
            FortiAnalyzerInstance.is_active)),
        event_metrics=metrics, ai_investigations_24h=ai,
        event_metrics_status="available" if ok else f"unavailable: {detail}")


@router.get("/incident-trend", response_model=list[TrendPoint], summary="Incidents created and closed per day (UTC)")
def incident_trend(days: int = Query(14, ge=1, le=90), p: Principal = Depends(require("dashboard.read")),
                   db: Session = DB):
    today = sessions.now().date()
    first = today - timedelta(days=days - 1)
    day_created = func.date(func.timezone("UTC", Incident.created_at))
    day_closed = func.date(func.timezone("UTC", Incident.closed_at))
    created = dict(db.execute(select(day_created, func.count()).where(day_created >= first).group_by(day_created)).all())
    closed = dict(db.execute(select(day_closed, func.count()).where(Incident.closed_at.is_not(None), day_closed >= first)
                             .group_by(day_closed)).all())
    return [TrendPoint(day=d, created=created.get(d, 0), closed=closed.get(d, 0))
            for d in (first + timedelta(days=i) for i in range(days))]
