"""Alert delivery: sends queued notifications to SNS and raises escalations.

Notifications are written to the database in the same transaction as the
incident (outbox), then delivered here with retries. A notification is unique
per (channel, dedup_key), so a retry or a replay never sends twice.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import sessionmaker

from soc_backend.models import NotificationRecord

log = logging.getLogger("soc.alerts")
MAX_ATTEMPTS = 8


@dataclass
class EscalationPolicy:
    topic_arn: str | None = None
    after_minutes: dict | None = None        # severity -> minutes an incident may stay new and unassigned

    def __post_init__(self) -> None:
        if self.after_minutes is None:
            self.after_minutes = {"critical": 15, "high": 60}


class AlertDispatcher:
    def __init__(self, factory: sessionmaker, sns, *, escalation: EscalationPolicy | None = None,
                 public_base_url: str | None = None, now=lambda: datetime.now(timezone.utc),
                 ai_topic_arn: str | None = None, ai_events: frozenset[str] = frozenset({"completed", "failed"})) -> None:
        self.factory, self.sns, self.escalation = factory, sns, escalation or EscalationPolicy()
        self.public_base_url, self._now = public_base_url, now
        self.ai_topic_arn, self.ai_events = ai_topic_arn, ai_events
        self.stats = {"alerts_sent": 0, "alerts_failed_attempts": 0, "alerts_abandoned": 0, "escalations_queued": 0,
                      "ai_notifications_queued": 0}

    def dispatch_once(self, limit: int = 20) -> int:
        """Send due notifications. Returns how many were sent."""
        sent = 0
        with self.factory() as db, db.begin():
            now = self._now()
            rows = db.scalars(select(NotificationRecord).where(
                NotificationRecord.status == "pending", NotificationRecord.channel == "sns",
                (NotificationRecord.next_attempt_at.is_(None)) | (NotificationRecord.next_attempt_at <= now))
                .order_by(NotificationRecord.created_at).limit(limit).with_for_update(skip_locked=True)).all()
            for n in rows:
                try:
                    payload = n.payload or {}
                    resp = self.sns.publish(
                        TopicArn=n.target, Subject=(n.subject or "[SOC] Notification")[:100],
                        Message=json.dumps(payload, indent=2, sort_keys=True),
                        MessageAttributes={
                            "event_type": {"DataType": "String", "StringValue": n.event_type},
                            "severity": {"DataType": "String", "StringValue": str(payload.get("severity", "none"))}})
                    n.status, n.provider_message_id, n.sent_at, n.error = "sent", resp.get("MessageId"), now, None
                    sent += 1
                    self.stats["alerts_sent"] += 1
                except Exception as e:  # delivery problems must not stop detection
                    n.attempts += 1
                    n.error = f"{type(e).__name__}: {e}"[:1000]
                    self.stats["alerts_failed_attempts"] += 1
                    if n.attempts >= MAX_ATTEMPTS:
                        n.status = "failed"
                        self.stats["alerts_abandoned"] += 1
                        log.error("alert %s abandoned after %d attempts: %s", n.dedup_key, n.attempts, n.error)
                    else:
                        n.next_attempt_at = now + timedelta(seconds=min(3600, 30 * 2 ** n.attempts))
                        log.warning("alert %s failed (attempt %d): %s", n.dedup_key, n.attempts, n.error)
        return sent

    def escalate_once(self) -> int:
        """Queue one escalation for each high/critical incident left new and unassigned for too long."""
        pol = self.escalation
        if not pol.topic_arn:
            return 0
        queued = 0
        with self.factory() as db, db.begin():
            for severity, minutes in pol.after_minutes.items():
                rows = db.execute(text("""
                    SELECT i.id, i.reference, i.title, i.created_at FROM incidents i
                    WHERE i.severity = :sev AND i.status = 'new' AND i.created_at <= :cutoff
                      AND NOT EXISTS (SELECT 1 FROM incident_assignments a
                                      WHERE a.incident_id = i.id AND a.unassigned_at IS NULL)
                      AND NOT EXISTS (SELECT 1 FROM notification_records n
                                      WHERE n.channel = 'sns' AND n.dedup_key = 'escalation|' || i.id::text)
                    ORDER BY i.created_at LIMIT 100"""),
                    {"sev": severity, "cutoff": self._now() - timedelta(minutes=minutes)}).all()
                for r in rows:
                    payload = {"event_type": "escalation", "incident": r.reference, "severity": severity,
                               "title": r.title, "created_at": r.created_at.isoformat(),
                               "reason": f"not assigned or triaged within {minutes} minutes"}
                    if self.public_base_url:
                        payload["link"] = f"{self.public_base_url}/incidents/{r.id}"
                    res = db.execute(insert(NotificationRecord).values(
                        incident_id=r.id, channel="sns", target=pol.topic_arn, dedup_key=f"escalation|{r.id}",
                        event_type="escalation", payload=payload,
                        subject=f"[SOC][ESCALATION][{severity.upper()}] {r.reference} not picked up"[:100],
                    ).on_conflict_do_nothing(index_elements=["channel", "dedup_key"]).returning(NotificationRecord.id))
                    queued += len(res.all())
        self.stats["escalations_queued"] += queued
        return queued

    def notify_ai_once(self) -> int:
        """Queue one notification for each AI investigation that finished in the last day: 'completed', or
        'failed' (which includes timed out). The model's free text is not put in the message."""
        if not self.ai_topic_arn or not self.ai_events:
            return 0
        statuses = [s for s, kind in (("completed", "completed"), ("failed", "failed"), ("timed_out", "failed"))
                    if kind in self.ai_events]
        queued = 0
        with self.factory() as db, db.begin():
            rows = db.execute(text("""
                SELECT a.id, a.status, a.trigger, a.completed_at, a.output #>> '{submission,assessment}' AS assessment,
                       a.output #>> '{submission,confidence}' AS confidence, i.id AS incident_id, i.reference, i.severity
                FROM ai_investigations a JOIN incidents i ON i.id = a.incident_id
                WHERE a.status = ANY(:statuses) AND a.completed_at > :since
                  AND NOT EXISTS (SELECT 1 FROM notification_records n
                                  WHERE n.channel = 'sns' AND n.dedup_key = 'ai|' || a.id::text)
                ORDER BY a.completed_at LIMIT 100"""),
                {"statuses": statuses, "since": self._now() - timedelta(days=1)}).all()
            for r in rows:
                ok = r.status == "completed"
                event_type = "ai_investigation_completed" if ok else "ai_investigation_failed"
                payload = {"event_type": event_type, "incident": r.reference, "severity": r.severity, "status": r.status,
                           "trigger": r.trigger, "finished_at": r.completed_at.isoformat()}
                if ok:
                    payload.update({"assessment": r.assessment, "confidence": r.confidence,
                                    "note": "AI assessment for analyst review; it does not change the incident."})
                if self.public_base_url:
                    payload["link"] = f"{self.public_base_url}/incidents/{r.incident_id}"
                subject = (f"[SOC][AI] {r.reference} investigation completed" if ok
                           else f"[SOC][AI][FAILED] {r.reference} investigation {r.status.replace('_', ' ')}")
                res = db.execute(insert(NotificationRecord).values(
                    incident_id=r.incident_id, channel="sns", target=self.ai_topic_arn, dedup_key=f"ai|{r.id}",
                    event_type=event_type, payload=payload, subject=subject[:100],
                ).on_conflict_do_nothing(index_elements=["channel", "dedup_key"]).returning(NotificationRecord.id))
                queued += len(res.all())
        self.stats["ai_notifications_queued"] += queued
        return queued
