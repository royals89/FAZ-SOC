"""Read-only access to the SOC database for the evidence tools.

Every read runs in a READ ONLY transaction with a statement timeout. In deployment the
agent connects as the database role soc_ai_reader, which has SELECT on these tables only.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from soc_backend.models import (DetectionResult, DetectionRule, DetectionRuleVersion, Firewall,
                                FortiAnalyzerInstance, Incident, IncidentEvent, Site)


def _ts(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _site(s: Site | None) -> dict | None:
    return {"code": s.code, "name": s.name, "country": s.country, "timezone": s.timezone} if s else None


def incident_dict(i: Incident) -> dict:
    return {"incident_id": str(i.id), "reference": i.reference, "title": i.title, "description": i.description,
            "detection_severity": i.severity, "status": i.status, "category": i.category, "source": i.source,
            "first_event_at": _ts(i.first_event_at), "last_event_at": _ts(i.last_event_at),
            "created_at": _ts(i.created_at), "closed_at": _ts(i.closed_at)}


class SocData:
    def __init__(self, factory: sessionmaker, statement_timeout_ms: int = 10_000) -> None:
        self.factory, self.statement_timeout_ms = factory, int(statement_timeout_ms)

    @contextmanager
    def _read(self):
        with self.factory() as db, db.begin():
            db.execute(text("SET TRANSACTION READ ONLY"))
            db.execute(text(f"SET LOCAL statement_timeout = {self.statement_timeout_ms}"))
            yield db

    def incident(self, incident_id: str) -> dict | None:
        with self._read() as db:
            i = db.get(Incident, uuid.UUID(incident_id))
            return incident_dict(i) if i else None

    def incident_context(self, incident_id: str) -> dict | None:
        with self._read() as db:
            i = db.get(Incident, uuid.UUID(incident_id))
            if i is None:
                return None
            fw = db.get(Firewall, i.firewall_id) if i.firewall_id else None
            site = db.get(Site, i.site_id) if i.site_id else (db.get(Site, fw.site_id) if fw and fw.site_id else None)
            rows = db.execute(
                select(DetectionResult, DetectionRuleVersion, DetectionRule)
                .join(DetectionRuleVersion, DetectionResult.rule_version_id == DetectionRuleVersion.id)
                .join(DetectionRule, DetectionRuleVersion.rule_id == DetectionRule.id)
                .where(DetectionResult.incident_id == i.id).order_by(DetectionResult.matched_at).limit(50)).all()
            n_events = db.scalar(select(func.count()).select_from(IncidentEvent)
                                 .where(IncidentEvent.incident_id == i.id)) or 0
            return {**incident_dict(i),
                    "firewall": {"devid": fw.devid, "name": fw.name} if fw else None, "site": _site(site),
                    "linked_event_count": n_events,
                    "detections": [{"rule_id": r.rule_key, "rule_name": r.name, "rule_version": v.version,
                                    "rule_severity": r.severity, "category": r.category, "devid": d.devid,
                                    "matched_at": _ts(d.matched_at), "event_count": d.event_count,
                                    "details": d.details} for d, v, r in rows]}

    def timeline(self, incident_id: str, limit: int, offset: int) -> dict:
        with self._read() as db:
            iid = uuid.UUID(incident_id)
            total = db.scalar(select(func.count()).select_from(IncidentEvent).where(IncidentEvent.incident_id == iid)) or 0
            rows = db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == iid)
                              .order_by(IncidentEvent.event_ts.asc().nulls_last(), IncidentEvent.event_id)
                              .limit(limit).offset(offset)).all()
            return {"total": total, "entries": [{"event_id": e.event_id, "ts": _ts(e.event_ts), "devid": e.devid,
                                                 "summary": e.summary} for e in rows]}

    def firewall(self, devid: str) -> dict | None:
        with self._read() as db:
            fw = db.scalar(select(Firewall).where(Firewall.devid == devid))
            if fw is None:
                return None
            faz = db.get(FortiAnalyzerInstance, fw.fortianalyzer_id) if fw.fortianalyzer_id else None
            return {"devid": fw.devid, "name": fw.name, "is_active": fw.is_active,
                    "site": _site(db.get(Site, fw.site_id) if fw.site_id else None),
                    "fortianalyzer": {"faz_id": faz.faz_id, "name": faz.name} if faz else None,
                    "first_seen_at": _ts(fw.first_seen_at), "last_seen_at": _ts(fw.last_seen_at),
                    "metadata": {m.key: m.value for m in fw.meta}}

    def rule(self, rule_id: str) -> dict | None:
        with self._read() as db:
            r = db.scalar(select(DetectionRule).where(DetectionRule.rule_key == rule_id))
            if r is None:
                return None
            v = db.scalar(select(DetectionRuleVersion).where(DetectionRuleVersion.rule_id == r.id)
                          .order_by(DetectionRuleVersion.version.desc()).limit(1))
            return {"rule_id": r.rule_key, "name": r.name, "category": r.category, "severity": r.severity,
                    "enabled": r.enabled, "version": v.version if v else None,
                    "definition": v.definition if v else None}

    def related(self, incident_id: str, days: int, limit: int, offset: int) -> dict | None:
        with self._read() as db:
            i = db.get(Incident, uuid.UUID(incident_id))
            if i is None:
                return None
            same = [Incident.correlation_key == i.correlation_key] if i.correlation_key else []
            if i.firewall_id:
                same.append(Incident.firewall_id == i.firewall_id)
            if i.category and i.site_id:
                same.append((Incident.category == i.category) & (Incident.site_id == i.site_id))
            if not same:
                return {"total": 0, "incidents": []}
            cond = [Incident.id != i.id, Incident.created_at >= i.created_at - timedelta(days=days), or_(*same)]
            total = db.scalar(select(func.count()).select_from(Incident).where(*cond)) or 0
            rows = db.scalars(select(Incident).where(*cond).order_by(Incident.created_at.desc(), Incident.id)
                              .limit(limit).offset(offset)).all()
            out = []
            for r in rows:
                why = []
                if i.correlation_key and r.correlation_key == i.correlation_key:
                    why.append("same_correlation_key")
                if i.firewall_id and r.firewall_id == i.firewall_id:
                    why.append("same_firewall")
                if i.category and i.site_id and r.category == i.category and r.site_id == i.site_id:
                    why.append("same_category_and_site")
                out.append({**incident_dict(r), "related_by": why})
            return {"total": total, "incidents": out}
