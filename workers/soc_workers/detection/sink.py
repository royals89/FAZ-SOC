"""Persist detections: detection results, incident correlation, audit entries and the alert outbox.

Modes
  observe  detections are recorded, no incident is created and nobody is alerted (threshold tuning)
  enforce  detections create or join incidents and queue alerts
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from soc_backend import audit
from soc_backend.models import (SEVERITIES, AiInvestigation, DetectionResult, DetectionRule, DetectionRuleVersion, Firewall, Incident,
                                IncidentEvent, NotificationRecord)

from .engine import Detection
from .rules import Rule

log = logging.getLogger("soc.detection")
ACTOR = audit.Actor(user_id=None, label="detection-engine")
OPEN_STATUSES = ("new", "triaged", "investigating", "contained")
MAX_EVENTS_PER_INCIDENT = 500
STORM_WINDOW = timedelta(minutes=10)


@dataclass
class AlertPolicy:
    topic_arn: str | None = None
    min_severity: str = "high"
    max_per_10_minutes: int = 30
    public_base_url: str | None = None

    def wants(self, severity: str) -> bool:
        return SEVERITIES.index(severity) >= SEVERITIES.index(self.min_severity)


def _dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def _title(d: Detection) -> str:
    parts = ", ".join(f"{k.split('.')[-1]}={v}" for k, v in d.correlation.items())
    return f"{d.rule.name} ({parts})"[:255]


def _description(d: Detection) -> str:
    ev = ", ".join(f"{k}={v}" for k, v in d.evidence.items() if k != "distinct_values_sample")
    return (f"{d.rule.description}\n\nDetected by rule {d.rule.id} (confidence: {d.rule.confidence}).\n"
            f"Evidence: {ev}.\nEvents in this detection: {d.event_count}.")


@dataclass
class AiPolicy:
    """Which new incidents get an AI investigation queued. Empty = none (the default).
    Queueing is one INSERT in the incident's transaction; detection never waits for the AI."""
    severities: frozenset[str] = frozenset()
    daily_limit: int = 100            # automatic investigations per UTC day; a cost guard

    def __post_init__(self) -> None:
        unknown = set(self.severities) - set(SEVERITIES)
        if unknown:
            raise ValueError(f"unknown severity in AI policy: {sorted(unknown)}")


class DetectionSink:
    def __init__(self, factory: sessionmaker, *, mode: str = "observe", alerts: AlertPolicy | None = None,
                 ai: AiPolicy | None = None) -> None:
        if mode not in ("observe", "enforce"):
            raise ValueError("mode must be observe or enforce")
        self.factory, self.mode, self.alerts, self.ai = factory, mode, alerts or AlertPolicy(), ai or AiPolicy()
        self._versions: dict[str, object] = {}
        self.stats = {"results": 0, "duplicates": 0, "incidents_created": 0, "incidents_joined": 0,
                      "alerts_queued": 0, "alerts_suppressed": 0, "ai_queued": 0, "ai_skipped_daily_limit": 0}

    # --- rules -----------------------------------------------------------------------------------
    def sync_rules(self, rules: list[Rule]) -> set[str]:
        """Register rule files in the database. A changed definition becomes a new version.
        The enabled flag is taken from the file only when the rule is first seen; afterwards the
        database (changed by an administrator) decides. Returns the enabled rule IDs."""
        with self.factory() as db, db.begin():
            for r in rules:
                row = db.scalar(select(DetectionRule).where(DetectionRule.rule_key == r.id).with_for_update())
                if row is None:
                    row = DetectionRule(rule_key=r.id, name=r.name, category=r.category, severity=r.severity,
                                        enabled=r.enabled)
                    db.add(row)
                    db.flush()
                else:
                    row.name, row.category, row.severity = r.name, r.category, r.severity
                latest = db.scalar(select(DetectionRuleVersion).where(DetectionRuleVersion.rule_id == row.id)
                                   .order_by(DetectionRuleVersion.version.desc()).limit(1))
                if latest is None or latest.definition_sha256 != r.sha256:
                    latest = DetectionRuleVersion(rule_id=row.id, version=(latest.version + 1 if latest else 1),
                                                  definition=r.definition, definition_sha256=r.sha256)
                    db.add(latest)
                    db.flush()
                    audit.record(db, ACTOR, "detection.rule.version", resource_type="detection_rule",
                                 resource_id=row.id, details={"rule_key": r.id, "version": latest.version,
                                                              "sha256": r.sha256})
                self._versions[r.id] = latest.id
            known = {r.id for r in rules}
            orphans = [k for k in db.scalars(select(DetectionRule.rule_key)).all() if k not in known]
        if orphans:
            log.warning("rules in the database without a rule file (not evaluated): %s", ", ".join(sorted(orphans)))
        return self.enabled_rules()

    def enabled_rules(self) -> set[str]:
        with self.factory() as db:
            return set(db.scalars(select(DetectionRule.rule_key).where(DetectionRule.enabled)).all())

    # --- detections ------------------------------------------------------------------------------
    def record(self, d: Detection) -> str:
        """Returns 'duplicate', 'observed', 'created' or 'joined'. One transaction per detection."""
        with self.factory() as db, db.begin():
            devid = d.devices[0] if len(d.devices) == 1 else None
            details = {"rule_id": d.rule.id, "severity": d.rule.severity, "confidence": d.rule.confidence,
                       "category": d.rule.category, "correlation": d.correlation, "correlation_key": d.correlation_key,
                       "evidence": d.evidence, "devices": d.devices, "mode": self.mode,
                       "first_event_at": _dt(d.first_event_at).isoformat(), "last_event_at": _dt(d.last_event_at).isoformat(),
                       "event_ids": [e["event_id"] for e in d.events]}
            rid = db.execute(insert(DetectionResult).values(
                rule_version_id=self._versions[d.rule.id], dedup_key=d.dedup_key, devid=devid,
                matched_at=_dt(d.matched_at), event_count=d.event_count, details=details,
            ).on_conflict_do_nothing(index_elements=["dedup_key"]).returning(DetectionResult.id)).scalar()
            if rid is None:
                self.stats["duplicates"] += 1
                return "duplicate"
            self.stats["results"] += 1
            if self.mode == "observe":
                return "observed"

            fw = db.scalar(select(Firewall).where(Firewall.devid == devid)) if devid else None
            inc = db.scalar(select(Incident).where(Incident.correlation_key == d.correlation_key,
                                                   Incident.status.in_(OPEN_STATUSES))
                            .order_by(Incident.created_at.desc()).limit(1).with_for_update())
            outcome = "joined"
            if inc is None:
                outcome = "created"
                inc = Incident(title=_title(d), description=_description(d), severity=d.rule.severity,
                               category=d.rule.category, source="detection", dedup_key=d.dedup_key,
                               correlation_key=d.correlation_key, firewall_id=fw.id if fw else None,
                               site_id=fw.site_id if fw else None, first_event_at=_dt(d.first_event_at),
                               last_event_at=_dt(d.last_event_at))
                db.add(inc)
                db.flush()
                db.refresh(inc)
                audit.record(db, ACTOR, "incident.create", resource_type="incident", resource_id=inc.id,
                             details={"reference": inc.reference, "rule_id": d.rule.id, "severity": inc.severity,
                                      "detection_result_id": str(rid)})
                self.stats["incidents_created"] += 1
                self._queue_alert(db, inc, d)
                self._queue_investigation(db, inc)
            else:
                inc.last_event_at = max(inc.last_event_at or _dt(d.last_event_at), _dt(d.last_event_at))
                inc.version += 1
                self.stats["incidents_joined"] += 1
            db.execute(text("UPDATE detection_results SET incident_id = :i WHERE id = :r"), {"i": inc.id, "r": rid})
            self._link_events(db, inc, d)
            return outcome

    def _queue_investigation(self, db: Session, inc: Incident) -> None:
        if inc.severity not in self.ai.severities:
            return
        day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        today = db.scalar(select(func.count()).select_from(AiInvestigation).where(
            AiInvestigation.trigger == "auto", AiInvestigation.created_at >= day)) or 0
        if today >= self.ai.daily_limit:
            self.stats["ai_skipped_daily_limit"] += 1
            log.warning("AI investigation not queued for %s: daily limit of %d reached", inc.reference, self.ai.daily_limit)
            return
        db.add(AiInvestigation(incident_id=inc.id, trigger="auto", status="queued"))
        self.stats["ai_queued"] += 1

    def _link_events(self, db: Session, inc: Incident, d: Detection) -> None:
        have = db.scalar(select(func.count()).select_from(IncidentEvent).where(IncidentEvent.incident_id == inc.id)) or 0
        room = MAX_EVENTS_PER_INCIDENT - have
        rows = [dict(incident_id=inc.id, event_id=e["event_id"], event_ts=_dt(e["ts"]), devid=e["device_id"],
                     summary=e["summary"]) for e in d.events[-room:]] if room > 0 else []
        if rows:
            db.execute(insert(IncidentEvent).values(rows).on_conflict_do_nothing(
                index_elements=["incident_id", "event_id"]))

    # --- alert outbox ----------------------------------------------------------------------------
    def _queue_alert(self, db: Session, inc: Incident, d: Detection) -> None:
        pol = self.alerts
        if not pol.wants(inc.severity):
            return
        event_type = {"critical": "critical_alert", "high": "high_alert"}.get(inc.severity, "incident_created")
        payload = {
            "event_type": event_type, "incident": inc.reference, "severity": inc.severity, "title": inc.title,
            "rule_id": d.rule.id, "category": d.rule.category, "confidence": d.rule.confidence,
            "correlation": d.correlation, "firewalls": d.devices, "event_count": d.event_count,
            "first_event_at": _dt(d.first_event_at).isoformat(), "last_event_at": _dt(d.last_event_at).isoformat(),
        }
        if pol.public_base_url:
            payload["link"] = f"{pol.public_base_url}/incidents/{inc.id}"
        status, error = "pending", None
        if not pol.topic_arn:
            status, error = "suppressed", "no alert topic configured"
        else:
            since = datetime.now(timezone.utc) - STORM_WINDOW
            recent = db.scalar(select(func.count()).select_from(NotificationRecord).where(
                NotificationRecord.channel == "sns", NotificationRecord.status.in_(("pending", "sent")),
                NotificationRecord.event_type != "alert_storm", NotificationRecord.created_at >= since)) or 0
            if recent >= pol.max_per_10_minutes:
                status, error = "suppressed", f"alert storm: more than {pol.max_per_10_minutes} alerts in 10 minutes"
                bucket = int(datetime.now(timezone.utc).timestamp() // STORM_WINDOW.total_seconds())
                db.execute(insert(NotificationRecord).values(
                    channel="sns", target=pol.topic_arn, dedup_key=f"alert_storm|{bucket}", event_type="alert_storm",
                    subject="[SOC] Alert storm: individual alerts are being suppressed",
                    payload={"event_type": "alert_storm", "limit_per_10_minutes": pol.max_per_10_minutes,
                             "message": "More incidents are being created than the alert limit allows. "
                                        "Open the SOC console for the full list."},
                ).on_conflict_do_nothing(index_elements=["channel", "dedup_key"]))
        db.execute(insert(NotificationRecord).values(
            incident_id=inc.id, channel="sns", target=pol.topic_arn or "unconfigured",
            dedup_key=f"incident_created|{inc.id}", event_type=event_type, status=status, error=error,
            subject=f"[SOC][{inc.severity.upper()}] {inc.reference} {d.rule.name}"[:100], payload=payload,
        ).on_conflict_do_nothing(index_elements=["channel", "dedup_key"]))
        self.stats["alerts_queued" if status == "pending" else "alerts_suppressed"] += 1

    # --- inventory -------------------------------------------------------------------------------
    def touch_firewalls(self, last_seen: dict[str, float]) -> None:
        """Update last-seen times of firewalls that are already registered. Unknown serials are not added."""
        if not last_seen:
            return
        with self.factory() as db, db.begin():
            for devid, ts in last_seen.items():
                db.execute(text("UPDATE firewalls SET last_seen_at = GREATEST(COALESCE(last_seen_at, :t), :t), "
                                "first_seen_at = COALESCE(first_seen_at, :t) WHERE devid = :d"),
                           {"t": _dt(ts), "d": devid})
