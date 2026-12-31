"""Read APIs over records produced by later milestones' workers:
/api/v1/detections, /api/v1/ai/investigations, /api/v1/reports, /api/v1/audit.

The report worker (Milestone 8) does not exist yet: endpoints that would start
its work answer 503 with a specific code instead of creating records nothing
will process. AI investigations are queued here and run by the AI worker
(ai/soc_ai); when the AI service is not enabled the request is refused the same way.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit
from ..deps import Principal, actor_for, DB, require
from ..errors import ApiError, not_found
from ..models import (AiEvidenceReference, AiInvestigation, AiToolCall, AuditEvent, DetectionResult, DetectionRule,
                      DetectionRuleVersion, Incident, Report, ReportSchedule)
from ..reports import FORMATS, REPORT_TYPES, BadReportRequest, validate_parameters
from ..reportstore import ReportFileMissing
from ..pagination import Page, PageParams, paginate
from ..schemas import In, Out, Str255
from .inventory import apply_changes, conflict

detections = APIRouter(prefix="/detections", tags=["detections"])
ai = APIRouter(prefix="/ai/investigations", tags=["ai"])
MAX_WAITING_REPORTS = 20
reports = APIRouter(prefix="/reports", tags=["reports"])
audit_router = APIRouter(prefix="/audit", tags=["audit"])


# --- Detections -------------------------------------------------------------------------
class RuleOut(Out):
    id: uuid.UUID
    rule_key: str
    name: str
    category: str
    severity: str
    enabled: bool
    updated_at: datetime


class RuleVersionOut(Out):
    id: uuid.UUID
    version: int
    definition: dict
    definition_sha256: str
    created_at: datetime


class RuleDetail(RuleOut):
    versions: list[RuleVersionOut]


class RuleUpdate(In):
    enabled: bool


class ResultOut(Out):
    id: uuid.UUID
    rule_version_id: uuid.UUID
    incident_id: uuid.UUID | None
    dedup_key: str
    devid: str | None
    matched_at: datetime
    event_count: int
    details: dict | None


@detections.get("/rules", response_model=Page[RuleOut], summary="List detection rules")
def list_rules(category: str | None = Query(None, max_length=64), enabled: bool | None = None,
               page: PageParams = Depends(), p: Principal = Depends(require("detection.read")),
               db: Session = DB):
    stmt = select(DetectionRule)
    if category:
        stmt = stmt.where(DetectionRule.category == category)
    if enabled is not None:
        stmt = stmt.where(DetectionRule.enabled == enabled)
    rows, total = paginate(db, stmt.order_by(DetectionRule.rule_key), page)
    return Page(items=rows, total=total, limit=page.limit, offset=page.offset)


@detections.get("/rules/{rule_id}", response_model=RuleDetail, summary="Get a rule with its versions")
def get_rule(rule_id: uuid.UUID, p: Principal = Depends(require("detection.read")), db: Session = DB):
    rule = db.get(DetectionRule, rule_id)
    if rule is None:
        raise not_found("rule")
    out = RuleDetail(**RuleOut.model_validate(rule).model_dump(), versions=[])
    out.versions = [RuleVersionOut.model_validate(v) for v in sorted(rule.versions, key=lambda v: -v.version)]
    return out


@detections.patch("/rules/{rule_id}", response_model=RuleOut, summary="Enable or disable a rule")
def update_rule(rule_id: uuid.UUID, body: RuleUpdate, request: Request,
                p: Principal = Depends(require("detection.manage")), db: Session = DB):
    rule = db.get(DetectionRule, rule_id, with_for_update=True)
    if rule is None:
        raise not_found("rule")
    if rule.enabled != body.enabled:
        rule.enabled = body.enabled
        audit.record(db, actor_for(request, p), "detection.rule.enable" if body.enabled else "detection.rule.disable",
                     resource_type="detection_rule", resource_id=rule.id, details={"rule_key": rule.rule_key})
        db.flush()
        db.refresh(rule)
    return rule


@detections.get("/results", response_model=Page[ResultOut], summary="List detection results")
def list_results(incident_id: uuid.UUID | None = None, rule_id: uuid.UUID | None = None,
                 devid: str | None = Query(None, max_length=64),
                 matched_from: datetime | None = None, matched_to: datetime | None = None,
                 page: PageParams = Depends(), p: Principal = Depends(require("detection.read")),
                 db: Session = DB):
    stmt = select(DetectionResult)
    if incident_id:
        stmt = stmt.where(DetectionResult.incident_id == incident_id)
    if rule_id:
        stmt = stmt.where(DetectionResult.rule_version_id.in_(
            select(DetectionRuleVersion.id).where(DetectionRuleVersion.rule_id == rule_id)))
    if devid:
        stmt = stmt.where(DetectionResult.devid == devid)
    if matched_from:
        stmt = stmt.where(DetectionResult.matched_at >= matched_from)
    if matched_to:
        stmt = stmt.where(DetectionResult.matched_at < matched_to)
    rows, total = paginate(db, stmt.order_by(DetectionResult.matched_at.desc(), DetectionResult.id), page)
    return Page(items=rows, total=total, limit=page.limit, offset=page.offset)


# --- AI investigations --------------------------------------------------------------------
class InvestigationOut(Out):
    id: uuid.UUID
    incident_id: uuid.UUID
    trigger: str
    status: str
    model_id: str | None
    prompt_version: str | None
    summary: str | None
    error: str | None
    # Suggested by the AI. The incident's own severity comes from the detection engine and is not changed.
    suggested_severity: str | None = None
    assessment: str | None = None
    confidence: str | None = None
    review_status: str
    reviewed_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class EvidenceOut(Out):
    event_id: str
    claim: str
    validated: bool


class ToolCallOut(Out):
    sequence: int
    tool_name: str
    arguments: dict
    result_summary: str | None
    status: str
    duration_ms: int | None


class InvestigationDetail(InvestigationOut):
    output: dict | None
    input_tokens: int | None
    output_tokens: int | None
    review_note: str | None
    evidence: list[EvidenceOut]
    tool_calls: list[ToolCallOut]


class InvestigationRequest(In):
    incident_id: uuid.UUID


class InvestigationReview(In):
    decision: Literal["accepted", "rejected"]
    note: str | None = Field(default=None, max_length=4000)


def _inv(inv: AiInvestigation) -> dict:
    sub = (inv.output or {}).get("submission") or {}
    d = {c: getattr(inv, c) for c in ("id", "incident_id", "trigger", "status", "model_id", "prompt_version", "summary",
                                      "error", "review_status", "reviewed_at", "started_at", "completed_at",
                                      "created_at", "output", "input_tokens", "output_tokens", "review_note")}
    return {**d, "suggested_severity": sub.get("suggested_severity"), "assessment": sub.get("assessment"),
            "confidence": sub.get("confidence")}


@ai.get("", response_model=Page[InvestigationOut], summary="List AI investigations")
def list_investigations(incident_id: uuid.UUID | None = None,
                        status: list[Literal["queued", "running", "completed", "failed", "timed_out"]] | None = Query(None),
                        review_status: Literal["pending", "accepted", "rejected"] | None = None,
                        page: PageParams = Depends(),
                        p: Principal = Depends(require("ai.read")), db: Session = DB):
    stmt = select(AiInvestigation)
    if incident_id:
        stmt = stmt.where(AiInvestigation.incident_id == incident_id)
    if status:
        stmt = stmt.where(AiInvestigation.status.in_(status))
    if review_status:
        stmt = stmt.where(AiInvestigation.review_status == review_status)
    rows, total = paginate(db, stmt.order_by(AiInvestigation.created_at.desc(), AiInvestigation.id), page)
    return Page[InvestigationOut](items=[_inv(r) for r in rows], total=total, limit=page.limit, offset=page.offset)


@ai.get("/{investigation_id}", response_model=InvestigationDetail, summary="Get one investigation with evidence")
def get_investigation(investigation_id: uuid.UUID, p: Principal = Depends(require("ai.read")),
                      db: Session = DB):
    inv = db.get(AiInvestigation, investigation_id)
    if inv is None:
        raise not_found("investigation")
    ev = db.scalars(select(AiEvidenceReference).where(AiEvidenceReference.investigation_id == inv.id)
                    .order_by(AiEvidenceReference.created_at, AiEvidenceReference.id)).all()
    calls = db.scalars(select(AiToolCall).where(AiToolCall.investigation_id == inv.id)
                       .order_by(AiToolCall.sequence)).all()
    return InvestigationDetail.model_validate({**_inv(inv), "evidence": ev, "tool_calls": calls})


@ai.post("", status_code=202, response_model=InvestigationOut,
         summary="Queue an AI investigation of an incident (runs asynchronously)")
def request_investigation(body: InvestigationRequest, request: Request,
                          p: Principal = Depends(require("ai.request")), db: Session = DB):
    settings = request.app.state.settings
    if not settings.ai_enabled:
        raise ApiError(503, "ai_not_configured", "AI investigation is not enabled in this deployment")
    if db.get(Incident, body.incident_id) is None:
        raise not_found("incident")
    day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    today = db.scalar(select(func.count()).select_from(AiInvestigation).where(AiInvestigation.created_at >= day)) or 0
    if today >= settings.ai_daily_limit:
        raise ApiError(429, "ai_daily_limit_reached",
                       f"The daily limit of {settings.ai_daily_limit} AI investigations is used up")
    inv = AiInvestigation(incident_id=body.incident_id, requested_by=p.user.id, trigger="analyst", status="queued")
    db.add(inv)
    try:
        db.flush()            # the partial unique index allows one queued or running investigation per incident
    except IntegrityError as e:
        db.rollback()
        raise ApiError(409, "investigation_in_progress",
                       "An investigation of this incident is already queued or running") from e
    db.refresh(inv)
    audit.record(db, actor_for(request, p), "ai.investigation.request", resource_type="ai_investigation",
                 resource_id=inv.id, details={"incident_id": str(body.incident_id)})
    return _inv(inv)


@ai.post("/{investigation_id}/review", response_model=InvestigationOut,
         summary="Record the analyst's review of a completed investigation")
def review_investigation(investigation_id: uuid.UUID, body: InvestigationReview, request: Request,
                         p: Principal = Depends(require("ai.review")), db: Session = DB):
    inv = db.get(AiInvestigation, investigation_id, with_for_update=True)
    if inv is None:
        raise not_found("investigation")
    if inv.status != "completed":
        raise ApiError(409, "not_reviewable", "Only a completed investigation can be reviewed")
    if inv.review_status != "pending":
        raise ApiError(409, "already_reviewed", "This investigation was already reviewed")
    inv.review_status, inv.reviewed_by, inv.review_note = body.decision, p.user.id, body.note
    inv.reviewed_at = datetime.now(timezone.utc)
    db.flush()
    audit.record(db, actor_for(request, p), "ai.investigation.review", resource_type="ai_investigation",
                 resource_id=inv.id, details={"decision": body.decision, "incident_id": str(inv.incident_id)})
    return _inv(inv)


# --- Reports ----------------------------------------------------------------------------------
_CRON_FIELD = re.compile(r"^(\*|[0-9]{1,2}(-[0-9]{1,2})?)(/[0-9]{1,2})?(,(\*|[0-9]{1,2}(-[0-9]{1,2})?)(/[0-9]{1,2})?)*$")


class ReportOut(Out):
    id: uuid.UUID
    report_type: str
    format: str
    status: str
    parameters: dict
    schedule_id: uuid.UUID | None
    error: str | None
    completed_at: datetime | None
    created_at: datetime
    attempts: int
    period_start: datetime | None
    period_end: datetime | None
    scheduled_for: datetime | None
    size_bytes: int | None
    sha256: str | None
    downloadable: bool = False


class ReportTypeOut(Out):
    key: str
    title: str
    period: str


class ScheduleOut(Out):
    id: uuid.UUID
    name: str
    report_type: str
    format: str
    cron_expression: str
    timezone: str
    parameters: dict
    enabled: bool
    last_run_at: datetime | None
    updated_at: datetime


def _cron(v: str | None) -> str | None:
    if v is None:
        return v
    fields = v.split()
    if len(fields) != 5 or not all(_CRON_FIELD.match(f) for f in fields):
        raise ValueError("cron_expression must have five numeric fields (minute hour day month weekday)")
    return " ".join(fields)


class ScheduleCreate(In):
    name: Str255 = Field(max_length=128)
    report_type: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    format: str = Field(pattern=r"^(pdf|csv|xlsx)$")
    cron_expression: str = Field(max_length=64)
    timezone: str = Field("UTC", max_length=64, pattern=r"^[A-Za-z0-9_+/-]+$")
    parameters: dict = {}
    enabled: bool = True

    _c = field_validator("cron_expression")(_cron)


class ScheduleUpdate(In):
    cron_expression: str | None = Field(None, max_length=64)
    timezone: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9_+/-]+$")
    parameters: dict | None = None
    enabled: bool | None = None

    _c = field_validator("cron_expression")(_cron)


class ReportRequest(In):
    report_type: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    format: str = Field(pattern=r"^(pdf|csv|xlsx)$")
    parameters: dict = {}


def _report_out(r: Report) -> ReportOut:
    out = ReportOut.model_validate(r)
    out.downloadable = r.status == "completed" and bool(r.storage_key)
    return out


def _check_report(report_type: str, parameters: dict) -> dict:
    try:
        return validate_parameters(report_type, parameters)
    except BadReportRequest as e:
        raise ApiError(422, "invalid_report", str(e)) from e


def _check_timezone(name: str) -> None:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ApiError(422, "invalid_timezone", f"Unknown time zone {name!r}") from e


@reports.get("", response_model=Page[ReportOut], summary="List reports")
def list_reports(page: PageParams = Depends(), p: Principal = Depends(require("report.read")),
                 db: Session = DB):
    rows, total = paginate(db, select(Report).order_by(Report.created_at.desc(), Report.id), page)
    return Page(items=[_report_out(r) for r in rows], total=total, limit=page.limit, offset=page.offset)


@reports.get("/types", response_model=list[ReportTypeOut], summary="Report types the worker can produce")
def report_types(p: Principal = Depends(require("report.read"))):
    return list(REPORT_TYPES.values())


@reports.post("", status_code=202, response_model=ReportOut, summary="Request a report")
def request_report(body: ReportRequest, request: Request, p: Principal = Depends(require("report.manage")),
                   db: Session = DB):
    if not request.app.state.settings.reports_enabled:
        raise ApiError(503, "report_worker_not_configured", "Report generation is not enabled in this environment")
    params = _check_report(body.report_type, body.parameters)
    waiting = db.scalar(select(func.count()).select_from(Report).where(Report.status.in_(("queued", "running"))))
    if waiting >= MAX_WAITING_REPORTS:
        raise ApiError(429, "too_many_reports", "Too many reports are already waiting; try again when they finish")
    r = Report(report_type=body.report_type, format=body.format, parameters=params, requested_by=p.user.id)
    db.add(r)
    db.flush()
    audit.record(db, actor_for(request, p), "report.request", resource_type="report", resource_id=r.id,
                 details={"report_type": r.report_type, "format": r.format, "parameters": params})
    db.commit()
    return _report_out(r)


@reports.get("/schedules", response_model=list[ScheduleOut], summary="List report schedules")
def list_schedules(p: Principal = Depends(require("report.read")), db: Session = DB):
    return db.scalars(select(ReportSchedule).order_by(ReportSchedule.name)).all()


@reports.post("/schedules", response_model=ScheduleOut, status_code=201,
              summary="Create a report schedule (stored only; nothing runs schedules until the report worker exists)")
def create_schedule(body: ScheduleCreate, request: Request, p: Principal = Depends(require("report.manage")),
                    db: Session = DB):
    params = _check_report(body.report_type, body.parameters)
    _check_timezone(body.timezone)
    s = ReportSchedule(**{**body.model_dump(), "parameters": params}, created_by=p.user.id)
    db.add(s)
    try:
        db.flush()
    except IntegrityError as e:
        raise conflict(db, "schedule name") from e
    audit.record(db, actor_for(request, p), "report.schedule.create", resource_type="report_schedule",
                 resource_id=s.id, details={"name": s.name})
    db.refresh(s)
    return s


@reports.patch("/schedules/{schedule_id}", response_model=ScheduleOut, summary="Update a report schedule")
def update_schedule(schedule_id: uuid.UUID, body: ScheduleUpdate, request: Request,
                    p: Principal = Depends(require("report.manage")), db: Session = DB):
    s = db.get(ReportSchedule, schedule_id, with_for_update=True)
    if s is None:
        raise not_found("schedule")
    if body.parameters is not None:
        body.parameters = _check_report(s.report_type, body.parameters)
    if body.timezone is not None:
        _check_timezone(body.timezone)
    changes = apply_changes(s, body)
    if changes:
        audit.record(db, actor_for(request, p), "report.schedule.update", resource_type="report_schedule",
                     resource_id=s.id, details={"changed": sorted(changes)})
        db.flush()
        db.refresh(s)
    return s


@reports.delete("/schedules/{schedule_id}", status_code=204, summary="Delete a report schedule")
def delete_schedule(schedule_id: uuid.UUID, request: Request, p: Principal = Depends(require("report.manage")),
                    db: Session = DB):
    s = db.get(ReportSchedule, schedule_id, with_for_update=True)
    if s is None:
        raise not_found("schedule")
    audit.record(db, actor_for(request, p), "report.schedule.delete", resource_type="report_schedule",
                 resource_id=s.id, details={"name": s.name})
    db.delete(s)


@reports.get("/{report_id}", response_model=ReportOut, summary="Get one report record")
def get_report(report_id: uuid.UUID, p: Principal = Depends(require("report.read")), db: Session = DB):
    r = db.get(Report, report_id)
    if r is None:
        raise not_found("report")
    return _report_out(r)


@reports.get("/{report_id}/download", summary="Download a completed report file")
def download_report(report_id: uuid.UUID, request: Request, p: Principal = Depends(require("report.read")),
                    db: Session = DB):
    r = db.get(Report, report_id)
    if r is None:
        raise not_found("report")
    store = request.app.state.report_store
    if store is None:
        raise ApiError(503, "report_store_not_configured", "Report storage is not configured in this environment")
    if r.status != "completed" or not r.storage_key:
        raise ApiError(409, "report_not_ready", f"This report is {r.status}; there is no file to download")
    try:
        data = store.get(r.storage_key)
    except ReportFileMissing as e:
        raise ApiError(404, "report_file_missing", "The report file is no longer in storage") from e
    except Exception as e:
        request.app.state.log.error("report download failed: %s", type(e).__name__)
        raise ApiError(503, "report_store_unavailable", "Report storage could not be read") from e
    if r.sha256 and hashlib.sha256(data).hexdigest() != r.sha256:
        audit.record(db, actor_for(request, p), "report.download", resource_type="report", resource_id=r.id,
                     outcome="failure", details={"reason": "checksum mismatch"})
        db.commit()
        raise ApiError(500, "report_integrity", "The stored file does not match its recorded checksum")
    audit.record(db, actor_for(request, p), "report.download", resource_type="report", resource_id=r.id,
                 details={"report_type": r.report_type, "format": r.format, "sha256": r.sha256})
    db.commit()
    day = (r.period_end or r.created_at).strftime("%Y%m%d")
    return Response(content=data, media_type=FORMATS[r.format], headers={
        "Content-Disposition": f'attachment; filename="{r.report_type}_{day}_{str(r.id)[:8]}.{r.format}"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


# --- Audit trail ----------------------------------------------------------------------------------
class AuditOut(Out):
    id: int
    occurred_at: datetime
    actor_user_id: uuid.UUID | None
    actor_label: str
    action: str
    resource_type: str | None
    resource_id: str | None
    outcome: str
    ip: Any
    correlation_id: str | None
    details: dict | None

    @field_validator("ip", mode="before")
    @classmethod
    def _ip(cls, v):
        return None if v is None else str(v)


class AuditPage(Out):
    items: list[AuditOut]
    next_before_id: int | None


@audit_router.get("/events", response_model=AuditPage, summary="Read the audit trail (newest first)")
def list_audit(action: str | None = Query(None, max_length=64, pattern=r"^[a-z_.]+$"),
               actor_user_id: uuid.UUID | None = None,
               resource_type: str | None = Query(None, max_length=64, pattern=r"^[a-z_]+$"),
               resource_id: str | None = Query(None, max_length=64),
               outcome: str | None = Query(None, pattern=r"^(success|denied|failure)$"),
               occurred_from: datetime | None = None, occurred_to: datetime | None = None,
               before_id: int | None = Query(None, ge=1, description="Return entries older than this ID"),
               limit: int = Query(100, ge=1, le=500),
               p: Principal = Depends(require("audit.read")), db: Session = DB):
    stmt = select(AuditEvent)
    filters = [
        (action, lambda v: AuditEvent.action == v), (actor_user_id, lambda v: AuditEvent.actor_user_id == v),
        (resource_type, lambda v: AuditEvent.resource_type == v), (resource_id, lambda v: AuditEvent.resource_id == v),
        (outcome, lambda v: AuditEvent.outcome == v), (occurred_from, lambda v: AuditEvent.occurred_at >= v),
        (occurred_to, lambda v: AuditEvent.occurred_at < v), (before_id, lambda v: AuditEvent.id < v),
    ]
    for value, cond in filters:
        if value is not None:
            stmt = stmt.where(cond(value))
    rows = db.scalars(stmt.order_by(AuditEvent.id.desc()).limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return AuditPage(items=[AuditOut.model_validate(r) for r in rows], next_before_id=rows[-1].id if more else None)
