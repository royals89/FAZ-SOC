"""Audit trail writer. audit_events is append-only (enforced by a database trigger).

Successful changes are audited in the SAME transaction as the change, so there
is never a change without a record or a record without a change. Denied and
failed attempts are written in their own transaction because the request's
transaction is rolled back.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session, sessionmaker

from .models import AuditEvent

log = logging.getLogger("soc.audit")


@dataclass
class Actor:
    user_id: object | None
    label: str
    ip: str | None = None
    user_agent: str | None = None
    correlation_id: str | None = None


def _row(actor: Actor, action: str, outcome: str, resource_type, resource_id, details) -> AuditEvent:
    return AuditEvent(actor_user_id=actor.user_id, actor_label=actor.label[:320], action=action, outcome=outcome,
                      resource_type=resource_type, resource_id=None if resource_id is None else str(resource_id),
                      ip=actor.ip, user_agent=(actor.user_agent or "")[:512] or None,
                      correlation_id=actor.correlation_id, details=details)


def record(db: Session, actor: Actor, action: str, *, resource_type: str | None = None, resource_id=None,
           outcome: str = "success", details: dict | None = None) -> None:
    """Add an audit row to the caller's transaction."""
    db.add(_row(actor, action, outcome, resource_type, resource_id, details))


def record_now(factory: sessionmaker, actor: Actor, action: str, *, resource_type: str | None = None,
               resource_id=None, outcome: str, details: dict | None = None) -> None:
    """Write an audit row in its own transaction (denials, failed logins)."""
    try:
        with factory() as s, s.begin():
            s.add(_row(actor, action, outcome, resource_type, resource_id, details))
    except Exception:
        # Never hide the original outcome from the caller, but make the gap visible.
        log.error("AUDIT WRITE FAILED action=%s outcome=%s actor=%s", action, outcome, actor.label, exc_info=True)
