"""/api/v1/incidents — incidents, assignment, notes, linked events, decisions."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field, StringConstraints
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from .. import audit
from ..deps import Principal, actor_for, deny, DB, load_access, require
from ..errors import ApiError, not_found
from ..models import (Firewall, Incident, IncidentAssignment, IncidentDecision, IncidentEvent, IncidentNote, Site,
                      User)
from ..pagination import Page, PageParams, paginate
from ..schemas import Decision, In, IncidentStatus, Out, Severity, Str255, Text10k, UserRef
from ..security import sessions

router = APIRouter(prefix="/incidents", tags=["incidents"])

# Allowed status changes. Reopening a closed incident needs incident.update_any.
TRANSITIONS: dict[str, set[str]] = {
    "new": {"triaged", "investigating", "closed"},
    "triaged": {"investigating", "closed"},
    "investigating": {"contained", "resolved", "closed"},
    "contained": {"investigating", "resolved"},
    "resolved": {"investigating", "closed"},
    "closed": {"investigating"},
}

EventId = Annotated[str, StringConstraints(pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")]   # ULID


class IncidentOut(Out):
    id: uuid.UUID
    reference: str
    title: str
    description: str | None
    severity: str
    status: str
    category: str | None
    source: str
    site_id: uuid.UUID | None
    firewall_id: uuid.UUID | None
    first_event_at: datetime | None
    last_event_at: datetime | None
    closed_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime
    assignee: UserRef | None = None
    event_count: int = 0


class IncidentCreate(In):
    title: Str255
    description: Text10k | None = None
    severity: Severity
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = None
    site_id: uuid.UUID | None = None
    firewall_id: uuid.UUID | None = None


class IncidentUpdate(In):
    version: int = Field(description="Version read by the client; the update is rejected if it has changed since")
    title: Str255 | None = None
    description: Text10k | None = None
    severity: Severity | None = None
    status: IncidentStatus | None = None
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = None


class AssignIn(In):
    assignee_id: uuid.UUID


class NoteIn(In):
    body: Text10k


class NoteOut(Out):
    id: uuid.UUID
    body: str
    author: UserRef
    created_at: datetime


class EventLinkIn(In):
    event_id: EventId
    event_ts: datetime | None = None
    devid: Annotated[str, StringConstraints(max_length=64)] | None = None
    summary: dict | None = Field(None, description="Small set of normalized fields for display; not the raw log")


class EventLinkOut(Out):
    id: uuid.UUID
    event_id: str
    event_ts: datetime | None
    devid: str | None
    summary: dict | None
    created_at: datetime


class DecisionIn(In):
    decision: Decision
    rationale: Text10k


class DecisionReviewIn(In):
    approve: bool
    comment: Text10k | None = None


class DecisionOut(Out):
    id: uuid.UUID
    decision: str
    rationale: str
    status: str
    proposer: UserRef
    reviewer: UserRef | None
    review_comment: str | None
    reviewed_at: datetime | None
    created_at: datetime


def _get(db: Session, incident_id: uuid.UUID, *, lock: bool = False) -> Incident:
    stmt = select(Incident).where(Incident.id == incident_id)
    inc = db.scalar(stmt.with_for_update() if lock else stmt)
    if inc is None:
        raise not_found("incident")
    return inc


def _active_assignment(db: Session, incident_id) -> IncidentAssignment | None:
    return db.scalar(select(IncidentAssignment).where(IncidentAssignment.incident_id == incident_id,
                                                      IncidentAssignment.unassigned_at.is_(None)))


def _out(db: Session, inc: Incident) -> IncidentOut:
    out = IncidentOut.model_validate(inc)
    a = _active_assignment(db, inc.id)
    out.assignee = UserRef.model_validate(a.assignee) if a else None
    out.event_count = db.scalar(select(func.count()).select_from(IncidentEvent)
                                .where(IncidentEvent.incident_id == inc.id)) or 0
    return out


def _require_update(request: Request, db: Session, p: Principal, inc: Incident, action: str) -> None:
    """Leads may change any incident; analysts only the incidents assigned to them."""
    if p.can("incident.update_any"):
        return
    a = _active_assignment(db, inc.id)
    if p.can("incident.update_assigned") and a is not None and a.assignee_id == p.user.id:
        return
    deny(request, p, action, resource_type="incident", resource_id=inc.id,
         message="This incident is not assigned to you")


@router.get("", response_model=Page[IncidentOut], summary="List incidents")
def list_incidents(
        status: list[IncidentStatus] | None = Query(None), severity: list[Severity] | None = Query(None),
        assignee: str | None = Query(None, description="'me', 'none' or a user ID", max_length=36),
        site_id: uuid.UUID | None = None, firewall_id: uuid.UUID | None = None,
        q: str | None = Query(None, min_length=2, max_length=100, description="Search in title and reference"),
        created_from: datetime | None = None, created_to: datetime | None = None,
        page: PageParams = Depends(), p: Principal = Depends(require("incident.read")), db: Session = DB):
    stmt = select(Incident)
    if status:
        stmt = stmt.where(Incident.status.in_(status))
    if severity:
        stmt = stmt.where(Incident.severity.in_(severity))
    if site_id:
        stmt = stmt.where(Incident.site_id == site_id)
    if firewall_id:
        stmt = stmt.where(Incident.firewall_id == firewall_id)
    if created_from:
        stmt = stmt.where(Incident.created_at >= created_from)
    if created_to:
        stmt = stmt.where(Incident.created_at < created_to)
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(or_(Incident.title.ilike(like, escape="\\"), Incident.reference.ilike(like, escape="\\")))
    if assignee:
        active = (IncidentAssignment.incident_id == Incident.id) & IncidentAssignment.unassigned_at.is_(None)
        if assignee == "none":
            stmt = stmt.where(~exists().where(active))
        else:
            try:
                uid = p.user.id if assignee == "me" else uuid.UUID(assignee)
            except ValueError as e:
                raise ApiError(422, "validation_error", "assignee must be 'me', 'none' or a user ID") from e
            stmt = stmt.where(exists().where(active & (IncidentAssignment.assignee_id == uid)))
    rows, total = paginate(db, stmt.order_by(Incident.created_at.desc(), Incident.id), page)
    return Page(items=[_out(db, r) for r in rows], total=total, limit=page.limit, offset=page.offset)


@router.post("", response_model=IncidentOut, status_code=201, summary="Create an incident manually")
def create_incident(body: IncidentCreate, request: Request, p: Principal = Depends(require("incident.create")),
                    db: Session = DB):
    if body.site_id and db.get(Site, body.site_id) is None:
        raise ApiError(422, "validation_error", "site_id does not exist")
    if body.firewall_id and db.get(Firewall, body.firewall_id) is None:
        raise ApiError(422, "validation_error", "firewall_id does not exist")
    inc = Incident(**body.model_dump(), source="manual", created_by=p.user.id)
    db.add(inc)
    db.flush()
    db.refresh(inc)
    audit.record(db, actor_for(request, p), "incident.create", resource_type="incident", resource_id=inc.id,
                 details={"reference": inc.reference, "severity": inc.severity})
    return _out(db, inc)


@router.get("/{incident_id}", response_model=IncidentOut, summary="Get one incident")
def get_incident(incident_id: uuid.UUID, p: Principal = Depends(require("incident.read")),
                 db: Session = DB):
    return _out(db, _get(db, incident_id))


@router.patch("/{incident_id}", response_model=IncidentOut, summary="Update an incident")
def update_incident(incident_id: uuid.UUID, body: IncidentUpdate, request: Request,
                    p: Principal = Depends(require("incident.update_assigned", "incident.update_any")),
                    db: Session = DB):
    inc = _get(db, incident_id, lock=True)
    _require_update(request, db, p, inc, "incident.update")
    if inc.version != body.version:
        raise ApiError(409, "version_conflict", "The incident was changed by someone else; reload and retry")
    changes: dict = {}
    for f in ("title", "description", "severity", "category"):
        new = getattr(body, f)
        if new is not None and new != getattr(inc, f):
            changes[f] = {"from": getattr(inc, f), "to": new}
            setattr(inc, f, new)
    if body.status is not None and body.status != inc.status:
        if body.status not in TRANSITIONS[inc.status]:
            raise ApiError(409, "invalid_transition", f"Cannot change status from {inc.status} to {body.status}")
        if inc.status == "closed" and not p.can("incident.update_any"):
            deny(request, p, "incident.reopen", resource_type="incident", resource_id=inc.id,
                 message="Only a SOC Lead can reopen a closed incident")
        if body.status == "closed":
            approved = db.scalar(select(func.count()).select_from(IncidentDecision).where(
                IncidentDecision.incident_id == inc.id, IncidentDecision.status == "approved"))
            if not approved:
                raise ApiError(409, "decision_required", "An approved decision is required before closing")
            inc.closed_at = sessions.now()
        else:
            inc.closed_at = None
        changes["status"] = {"from": inc.status, "to": body.status}
        inc.status = body.status
    if changes:
        inc.version += 1
        audit.record(db, actor_for(request, p), "incident.update", resource_type="incident", resource_id=inc.id,
                     details={"changes": changes})
        db.flush()
        db.refresh(inc)
    return _out(db, inc)


@router.post("/{incident_id}/assign", response_model=IncidentOut, summary="Assign or reassign an incident")
def assign(incident_id: uuid.UUID, body: AssignIn, request: Request,
           p: Principal = Depends(require("incident.assign")), db: Session = DB):
    inc = _get(db, incident_id, lock=True)
    assignee = db.get(User, body.assignee_id)
    if assignee is None or not assignee.is_active:
        raise ApiError(422, "validation_error", "assignee does not exist or is disabled")
    _, perms = load_access(db, assignee.id)
    if "incident.update_assigned" not in perms:
        raise ApiError(422, "validation_error", "assignee does not have a role that can work on incidents")
    current = _active_assignment(db, inc.id)
    if current is not None and current.assignee_id == assignee.id:
        return _out(db, inc)
    previous = None
    if current is not None:
        previous = str(current.assignee_id)
        current.unassigned_at = sessions.now()
        db.flush()
    db.add(IncidentAssignment(incident_id=inc.id, assignee_id=assignee.id, assigned_by=p.user.id))
    inc.version += 1
    audit.record(db, actor_for(request, p), "incident.assign", resource_type="incident", resource_id=inc.id,
                 details={"assignee_id": str(assignee.id), "previous_assignee_id": previous})
    db.flush()
    db.refresh(inc)
    return _out(db, inc)


@router.delete("/{incident_id}/assignment", response_model=IncidentOut, summary="Remove the current assignment")
def unassign(incident_id: uuid.UUID, request: Request, p: Principal = Depends(require("incident.assign")),
             db: Session = DB):
    inc = _get(db, incident_id, lock=True)
    current = _active_assignment(db, inc.id)
    if current is not None:
        current.unassigned_at = sessions.now()
        inc.version += 1
        audit.record(db, actor_for(request, p), "incident.unassign", resource_type="incident", resource_id=inc.id,
                     details={"previous_assignee_id": str(current.assignee_id)})
        db.flush()
        db.refresh(inc)
    return _out(db, inc)


@router.get("/{incident_id}/notes", response_model=Page[NoteOut], summary="List notes")
def list_notes(incident_id: uuid.UUID, page: PageParams = Depends(),
               p: Principal = Depends(require("incident.read")), db: Session = DB):
    _get(db, incident_id)
    rows, total = paginate(db, select(IncidentNote).where(IncidentNote.incident_id == incident_id)
                           .order_by(IncidentNote.created_at, IncidentNote.id), page)
    return Page(items=rows, total=total, limit=page.limit, offset=page.offset)


@router.post("/{incident_id}/notes", response_model=NoteOut, status_code=201, summary="Add a note")
def add_note(incident_id: uuid.UUID, body: NoteIn, request: Request,
             p: Principal = Depends(require("incident.update_assigned", "incident.update_any")),
             db: Session = DB):
    inc = _get(db, incident_id)
    _require_update(request, db, p, inc, "incident.note")
    note = IncidentNote(incident_id=inc.id, author_id=p.user.id, body=body.body)
    db.add(note)
    db.flush()
    audit.record(db, actor_for(request, p), "incident.note", resource_type="incident", resource_id=inc.id,
                 details={"note_id": str(note.id)})
    db.refresh(note)
    return note


@router.get("/{incident_id}/events", response_model=Page[EventLinkOut], summary="List linked events")
def list_events(incident_id: uuid.UUID, page: PageParams = Depends(),
                p: Principal = Depends(require("incident.read")), db: Session = DB):
    _get(db, incident_id)
    rows, total = paginate(db, select(IncidentEvent).where(IncidentEvent.incident_id == incident_id)
                           .order_by(IncidentEvent.event_ts.nulls_last(), IncidentEvent.event_id), page)
    return Page(items=rows, total=total, limit=page.limit, offset=page.offset)


@router.post("/{incident_id}/events", response_model=EventLinkOut, status_code=201, summary="Link an event")
def link_event(incident_id: uuid.UUID, body: EventLinkIn, request: Request,
               p: Principal = Depends(require("incident.update_assigned", "incident.update_any")),
               db: Session = DB):
    inc = _get(db, incident_id, lock=True)
    _require_update(request, db, p, inc, "incident.link_event")
    if db.scalar(select(IncidentEvent.id).where(IncidentEvent.incident_id == inc.id,
                                                IncidentEvent.event_id == body.event_id)):
        raise ApiError(409, "already_linked", "This event is already linked to the incident")
    if body.summary is not None and len(str(body.summary)) > 4000:
        raise ApiError(422, "validation_error", "summary is too large; link the event, do not copy the log")
    link = IncidentEvent(incident_id=inc.id, **body.model_dump())
    db.add(link)
    if body.event_ts:
        inc.first_event_at = min(inc.first_event_at or body.event_ts, body.event_ts)
        inc.last_event_at = max(inc.last_event_at or body.event_ts, body.event_ts)
    db.flush()
    audit.record(db, actor_for(request, p), "incident.link_event", resource_type="incident", resource_id=inc.id,
                 details={"event_id": body.event_id})
    db.refresh(link)
    return link


@router.get("/{incident_id}/decisions", response_model=list[DecisionOut], summary="List decisions")
def list_decisions(incident_id: uuid.UUID, p: Principal = Depends(require("incident.read")),
                   db: Session = DB):
    _get(db, incident_id)
    return db.scalars(select(IncidentDecision).where(IncidentDecision.incident_id == incident_id)
                      .order_by(IncidentDecision.created_at, IncidentDecision.id)).all()


@router.post("/{incident_id}/decisions", response_model=DecisionOut, status_code=201, summary="Propose a decision")
def propose_decision(incident_id: uuid.UUID, body: DecisionIn, request: Request,
                     p: Principal = Depends(require("decision.propose")), db: Session = DB):
    inc = _get(db, incident_id, lock=True)
    _require_update(request, db, p, inc, "decision.propose")
    if inc.status == "closed":
        raise ApiError(409, "incident_closed", "The incident is closed")
    if db.scalar(select(IncidentDecision.id).where(IncidentDecision.incident_id == inc.id,
                                                   IncidentDecision.status == "pending")):
        raise ApiError(409, "decision_pending", "A decision is already waiting for review")
    d = IncidentDecision(incident_id=inc.id, decision=body.decision, rationale=body.rationale, proposed_by=p.user.id)
    db.add(d)
    db.flush()
    audit.record(db, actor_for(request, p), "decision.propose", resource_type="incident", resource_id=inc.id,
                 details={"decision_id": str(d.id), "decision": d.decision})
    db.refresh(d)
    return d


@router.post("/{incident_id}/decisions/{decision_id}/review", response_model=DecisionOut,
             summary="Approve or reject a proposed decision")
def review_decision(incident_id: uuid.UUID, decision_id: uuid.UUID, body: DecisionReviewIn, request: Request,
                    p: Principal = Depends(require("decision.approve")), db: Session = DB):
    d = db.scalar(select(IncidentDecision).where(IncidentDecision.id == decision_id,
                                                 IncidentDecision.incident_id == incident_id).with_for_update())
    if d is None:
        raise not_found("decision")
    if d.status != "pending":
        raise ApiError(409, "already_reviewed", "This decision has already been reviewed")
    if request.app.state.settings.require_four_eyes and d.proposed_by == p.user.id:
        deny(request, p, "decision.review", resource_type="incident", resource_id=incident_id,
             details={"decision_id": str(d.id), "reason": "four_eyes"},
             message="A decision cannot be reviewed by the person who proposed it")
    d.status = "approved" if body.approve else "rejected"
    d.reviewed_by, d.review_comment, d.reviewed_at = p.user.id, body.comment, sessions.now()
    db.flush()
    audit.record(db, actor_for(request, p), "decision.review", resource_type="incident", resource_id=incident_id,
                 details={"decision_id": str(d.id), "result": d.status})
    db.refresh(d)
    return d
