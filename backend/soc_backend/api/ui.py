"""Read models the web interface needs on top of the resource APIs:
rule statistics, incident history, assignable users, pipeline health, effective settings,
and per-user saved views. Everything here is authorized in the API; the interface hiding a
control is a convenience, never the protection.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, case, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import rbac
from ..deps import DB, Principal, require
from ..errors import ApiError, not_found
from ..models import (AiInvestigation, AuditEvent, DetectionResult, DetectionRule, DetectionRuleVersion, Incident,
                      IncidentDecision, NotificationRecord, PipelineDeadLetter, Role, SavedView, StreamCheckpoint,
                      User, UserRoleAssignment)
from ..schemas import In, Out, UserRef
from ..security import sessions

router = APIRouter(tags=["interface"])


# --- Detection rule statistics ---------------------------------------------------------------
class RuleStats(BaseModel):
    rule_id: uuid.UUID
    rule_key: str
    detections: int
    events: int
    incidents: int
    last_matched_at: datetime | None
    true_positives: int          # incidents with an APPROVED true_positive or escalated decision
    false_positives: int         # incidents with an APPROVED false_positive or benign_expected decision
    undecided: int


class RuleStatsOut(BaseModel):
    window_days: int
    items: list[RuleStats]


@router.get("/detections/rule-stats", response_model=RuleStatsOut,
            summary="Detections, incidents and analyst verdicts per rule")
def rule_stats(days: int = Query(7, ge=1, le=90), p: Principal = Depends(require("detection.read")),
               db: Session = DB):
    since = sessions.now() - timedelta(days=days)
    counts = {r.rule_id: r for r in db.execute(
        select(DetectionRuleVersion.rule_id, func.count().label("detections"),
               func.coalesce(func.sum(DetectionResult.event_count), 0).label("events"),
               func.count(func.distinct(DetectionResult.incident_id)).label("incidents"),
               func.max(DetectionResult.matched_at).label("last"))
        .join(DetectionRuleVersion, DetectionRuleVersion.id == DetectionResult.rule_version_id)
        .where(DetectionResult.matched_at >= since).group_by(DetectionRuleVersion.rule_id)).all()}
    # one verdict per incident: its most recent approved decision
    latest = (select(IncidentDecision.incident_id, IncidentDecision.decision,
                     func.row_number().over(partition_by=IncidentDecision.incident_id,
                                            order_by=IncidentDecision.reviewed_at.desc()).label("n"))
              .where(IncidentDecision.status == "approved").subquery())
    inc = (select(DetectionRuleVersion.rule_id, DetectionResult.incident_id)
           .join(DetectionRuleVersion, DetectionRuleVersion.id == DetectionResult.rule_version_id)
           .where(DetectionResult.matched_at >= since, DetectionResult.incident_id.is_not(None)).distinct().subquery())
    tp = func.count(case((latest.c.decision.in_(("true_positive", "escalated")), 1)))
    fp = func.count(case((latest.c.decision.in_(("false_positive", "benign_expected")), 1)))
    verdicts = {r.rule_id: r for r in db.execute(
        select(inc.c.rule_id, tp.label("tp"), fp.label("fp"))
        .join(latest, and_(latest.c.incident_id == inc.c.incident_id, latest.c.n == 1), isouter=True)
        .group_by(inc.c.rule_id)).all()}
    items = []
    for rule in db.scalars(select(DetectionRule).order_by(DetectionRule.rule_key)).all():
        c, v = counts.get(rule.id), verdicts.get(rule.id)
        incidents = c.incidents if c else 0
        t, f = (v.tp, v.fp) if v else (0, 0)
        items.append(RuleStats(rule_id=rule.id, rule_key=rule.rule_key, detections=c.detections if c else 0,
                               events=int(c.events) if c else 0, incidents=incidents,
                               last_matched_at=c.last if c else None, true_positives=t, false_positives=f,
                               undecided=max(incidents - t - f, 0)))
    return RuleStatsOut(window_days=days, items=items)


# --- Incident history ------------------------------------------------------------------------
class HistoryOut(Out):
    id: int
    occurred_at: datetime
    actor_label: str
    action: str
    outcome: str
    details: dict | None


@router.get("/incidents/{incident_id}/history", response_model=list[HistoryOut],
            summary="Audit entries of one incident (who changed what, when)")
def incident_history(incident_id: uuid.UUID, limit: int = Query(100, ge=1, le=200),
                     p: Principal = Depends(require("incident.read")), db: Session = DB):
    if db.get(Incident, incident_id) is None:
        raise not_found("incident")
    # Addresses and browser details stay in the full audit trail (audit.read).
    return db.scalars(select(AuditEvent).where(AuditEvent.resource_type == "incident",
                                               AuditEvent.resource_id == str(incident_id))
                      .order_by(AuditEvent.id.desc()).limit(limit)).all()


# --- People an incident can be assigned to ---------------------------------------------------
@router.get("/users/assignable", response_model=list[UserRef], summary="Active analysts and leads")
def assignable_users(p: Principal = Depends(require("incident.assign")), db: Session = DB):
    ids = (select(UserRoleAssignment.user_id).join(Role, Role.id == UserRoleAssignment.role_id)
           .where(Role.name.in_((rbac.ROLE_ANALYST, rbac.ROLE_LEAD))))
    return db.scalars(select(User).where(User.is_active, User.id.in_(ids))
                      .order_by(func.lower(func.coalesce(User.display_name, User.email, User.oidc_subject)))
                      .limit(500)).all()


# --- Pipeline health -------------------------------------------------------------------------
class ConsumerHealth(BaseModel):
    consumer: str
    stream: str
    shards: int
    shards_ended: int
    last_progress_at: datetime | None
    oldest_event_arrival_at: datetime | None       # arrival time of the last record read on the slowest shard
    lag_seconds: int | None                        # now - that arrival time; None when nothing was read yet


class Failure(BaseModel):
    at: datetime
    component: str
    reason: str
    detail: str | None


class PipelineHealth(BaseModel):
    generated_at: datetime
    consumers: list[ConsumerHealth]
    dead_letters_24h: dict[str, int]               # "<consumer>:<reason>" -> count
    notifications_24h: dict[str, int]              # status -> count
    ai_investigations_24h: dict[str, int]          # status -> count
    recent_failures: list[Failure]


@router.get("/health/pipeline", response_model=PipelineHealth,
            summary="What the stream workers, alert delivery and AI worker recorded in the database")
def pipeline_health(p: Principal = Depends(require("dashboard.read")), db: Session = DB):
    now = sessions.now()
    day = now - timedelta(hours=24)
    consumers = []
    for r in db.execute(select(StreamCheckpoint.consumer, StreamCheckpoint.stream, func.count().label("shards"),
                               func.count(case((StreamCheckpoint.shard_ended, 1))).label("ended"),
                               func.max(StreamCheckpoint.updated_at).label("progress"),
                               func.min(case((StreamCheckpoint.shard_ended.is_(False), StreamCheckpoint.arrival_at))).label("oldest"))
                        .group_by(StreamCheckpoint.consumer, StreamCheckpoint.stream)
                        .order_by(StreamCheckpoint.consumer)).all():
        consumers.append(ConsumerHealth(
            consumer=r.consumer, stream=r.stream, shards=r.shards, shards_ended=r.ended, last_progress_at=r.progress,
            oldest_event_arrival_at=r.oldest,
            lag_seconds=max(int((now - r.oldest).total_seconds()), 0) if r.oldest else None))
    dead = {f"{c}:{reason}": n for c, reason, n in db.execute(
        select(PipelineDeadLetter.consumer, PipelineDeadLetter.reason, func.count())
        .where(PipelineDeadLetter.created_at >= day).group_by(PipelineDeadLetter.consumer, PipelineDeadLetter.reason)).all()}
    notes = dict(db.execute(select(NotificationRecord.status, func.count())
                            .where(NotificationRecord.created_at >= day).group_by(NotificationRecord.status)).all())
    ai = dict(db.execute(select(AiInvestigation.status, func.count())
                         .where(AiInvestigation.created_at >= day).group_by(AiInvestigation.status)).all())
    failures = [Failure(at=d.created_at, component=d.consumer, reason=d.reason, detail=(d.error or "")[:300] or None)
                for d in db.scalars(select(PipelineDeadLetter).order_by(PipelineDeadLetter.id.desc()).limit(15)).all()]
    failures += [Failure(at=n.updated_at, component="alert delivery", reason=n.status, detail=(n.error or "")[:300] or None)
                 for n in db.scalars(select(NotificationRecord).where(NotificationRecord.status == "failed")
                                     .order_by(NotificationRecord.updated_at.desc()).limit(15)).all()]
    failures += [Failure(at=a.completed_at or a.created_at, component="ai investigation", reason=a.status,
                         detail=(a.error or "")[:300] or None)
                 for a in db.scalars(select(AiInvestigation).where(AiInvestigation.status.in_(("failed", "timed_out")))
                                     .order_by(AiInvestigation.created_at.desc()).limit(15)).all()]
    failures.sort(key=lambda f: f.at, reverse=True)
    return PipelineHealth(generated_at=now, consumers=consumers, dead_letters_24h=dead, notifications_24h=notes,
                          ai_investigations_24h=ai, recent_failures=failures[:30])


# --- Effective settings (read-only) ----------------------------------------------------------
@router.get("/admin/settings", summary="Settings this API process runs with. Set at deployment; not editable here")
def effective_settings(request: Request, p: Principal = Depends(require("admin.config"))) -> dict:
    s = request.app.state.settings
    return {
        "environment": s.environment,
        "public_base_url": s.public_base_url,
        "identity_provider": {"configured": s.oidc is not None, "issuer": s.oidc.issuer if s.oidc else None,
                              "groups_claim": s.oidc.groups_claim if s.oidc else None,
                              "group_role_map": dict(s.oidc.group_role_map) if s.oidc else {}},
        "event_search": {"configured": bool(s.opensearch_endpoint), "retention_days": 7},
        "archive": {"retention_days": 90},
        "ai": {"enabled": s.ai_enabled, "daily_limit": s.ai_daily_limit},
        "session": {"idle_minutes": s.session_idle_minutes, "absolute_hours": s.session_absolute_hours},
        "managed_elsewhere": {
            "model": "SOC_AI_MODEL_ID on the agent runtime (Terraform ai_model_id)",
            "alert_destinations": "SNS topic subscriptions (Terraform alert_subscriptions, escalation_subscriptions)",
            "retention": "OpenSearch 7-day policy and S3 lifecycle (Terraform)",
        },
    }


# --- Saved views -----------------------------------------------------------------------------
PAGES = ("events", "incidents", "detections", "investigations", "inventory", "audit")


class ViewIn(In):
    page: Literal["events", "incidents", "detections", "investigations", "inventory", "audit"]
    name: str = Field(min_length=1, max_length=80)
    params: dict[str, str | int | bool | None] = Field(max_length=30)

    @field_validator("params")
    @classmethod
    def _bounded(cls, v: dict) -> dict:
        for k, val in v.items():
            if len(k) > 40 or (isinstance(val, str) and len(val) > 300):
                raise ValueError("filter name or value too long")
        return v


class ViewOut(Out):
    id: uuid.UUID
    page: str
    name: str
    params: dict
    created_at: datetime


@router.get("/views", response_model=list[ViewOut], summary="The caller's saved filter sets")
def list_views(page: str | None = Query(None, max_length=32), p: Principal = Depends(require("dashboard.read")),
               db: Session = DB):
    stmt = select(SavedView).where(SavedView.user_id == p.user.id)
    if page:
        stmt = stmt.where(SavedView.page == page)
    return db.scalars(stmt.order_by(SavedView.page, func.lower(SavedView.name)).limit(200)).all()


@router.post("/views", response_model=ViewOut, status_code=201, summary="Save a filter set under a name")
def create_view(body: ViewIn, p: Principal = Depends(require("view.save")), db: Session = DB):
    if (db.scalar(select(func.count()).select_from(SavedView).where(SavedView.user_id == p.user.id)) or 0) >= 100:
        raise ApiError(409, "limit_reached", "At most 100 saved views per user")
    view = SavedView(user_id=p.user.id, page=body.page, name=body.name.strip(), params=body.params)
    db.add(view)
    try:
        db.flush()
    except IntegrityError as e:
        raise ApiError(409, "conflict", "A view with this name already exists on this page") from e
    db.refresh(view)
    return view


@router.delete("/views/{view_id}", status_code=204, summary="Delete one of the caller's saved views")
def delete_view(view_id: uuid.UUID, p: Principal = Depends(require("view.save")), db: Session = DB):
    n = db.execute(delete(SavedView).where(SavedView.id == view_id, SavedView.user_id == p.user.id)).rowcount
    if not n:
        raise not_found("view")
    return Response(status_code=204)
