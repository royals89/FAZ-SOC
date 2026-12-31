"""Report content. Every number comes from PostgreSQL (incidents, detections, AI, pipeline state) or from
the stored daily event statistics. Where a source has no data the report says so; nothing is estimated."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from soc_backend.reports import REPORT_TYPES, day_bounds

from .stats import Stats

SEVERITY_ORDER = ["critical", "high", "medium", "low", "info"]
LEVEL_ORDER = ["emergency", "alert", "critical", "error", "warning", "notice", "information", "debug"]
HIGH_LEVELS = ("emergency", "alert", "critical", "error")


@dataclass
class Section:
    title: str
    columns: list[str]
    rows: list[list]
    note: str | None = None


@dataclass
class ReportDoc:
    title: str
    report_type: str
    period: str
    timezone: str
    generated_at: datetime
    summary: list[tuple[str, object]] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)
    demo_data: bool = False


class Builder:
    def __init__(self, db: Session, report_type: str, start: date, end: date, tz: ZoneInfo, now: datetime,
                 archive: list[list] | None = None, archive_note: str | None = None, demo_data: bool = False) -> None:
        self.db, self.type, self.start, self.end, self.tz, self.now = db, report_type, start, end, tz, now
        self.ps, self.pe = day_bounds(start, tz)[0], day_bounds(end, tz)[1]
        self.q = {"ps": self.ps, "pe": self.pe}
        self.stats = Stats(db, start, end)
        self.archive, self.archive_note, self.demo = archive, archive_note, demo_data
        self.firewalls = {r.devid: r for r in db.execute(text(
            "SELECT f.devid, f.name, f.last_seen_at, f.is_active, s.code AS site FROM firewalls f "
            "LEFT JOIN sites s ON s.id = f.site_id"))}

    # --- helpers ----------------------------------------------------------------------------
    def rows(self, sql: str, **extra) -> list:
        return self.db.execute(text(sql), {**self.q, **extra}).all()

    def local(self, dt: datetime | None) -> str:
        return dt.astimezone(self.tz).strftime("%Y-%m-%d %H:%M") if dt else ""

    def fw(self, devid: str) -> str:
        f = self.firewalls.get(devid)
        return f"{f.name} ({devid})" if f and f.name else devid

    def site(self, devid: str) -> str:
        f = self.firewalls.get(devid)
        return (f.site if f and f.site else "(no site assigned)") if f else "(device not registered)"

    # --- sections ---------------------------------------------------------------------------
    def coverage(self) -> Section:
        s = self.stats
        note = None
        if s.missing:
            note = (f"No event statistics for {len(s.missing)} of {len(s.days)} days: "
                    + ", ".join(d.isoformat() for d in s.missing[:31]) + (" ..." if len(s.missing) > 31 else "")
                    + ". Event counts in this report cover the remaining days only. Events for the missing days "
                      "are in the S3 archive if they were received.")
        return Section("Event volume by day", ["Day", "Events"],
                       [[d.isoformat(), s.day_total(d) if d in s.covered else "no statistics"] for d in s.days], note)

    def categories(self) -> Section:
        sub = self.stats.sum("subtype")
        return Section("Security event categories", ["Log type", "Subtype", "Events"],
                       [[*k.split("/", 1), n] for k, n in sorted(sub.items(), key=lambda x: -x[1])])

    def severity(self) -> Section:
        sev = self.stats.sum("severity")
        known = [[k, sev[k]] for k in LEVEL_ORDER if k in sev]
        other = [[k, n] for k, n in sorted(sev.items()) if k not in LEVEL_ORDER]
        return Section("Severity breakdown (FortiGate log level)", ["Level", "Events"], known + other)

    def _device_rows(self) -> list[tuple[str, int, int]]:
        dev, ds = self.stats.sum("device"), self.stats.sum("device_severity")
        out = []
        for d, n in dev.items():
            high = sum(c for k, c in ds.items() if k.rsplit("|", 1)[0] == d and k.rsplit("|", 1)[1] in HIGH_LEVELS)
            out.append((d, n, high))
        return sorted(out, key=lambda x: -x[1])

    def top_firewalls(self, limit: int | None = 20) -> Section:
        rows = [[self.fw(d), self.site(d), n, high] for d, n, high in self._device_rows()]
        return Section("Top firewalls" if limit else "Firewalls", ["Firewall", "Site", "Events", "Error level or above"],
                       rows[:limit] if limit else rows)

    def top_sites(self, limit: int | None = 20) -> Section:
        agg: dict[str, list[int]] = {}
        for d, n, high in self._device_rows():
            a = agg.setdefault(self.site(d), [0, 0, 0])
            a[0] += n; a[1] += high; a[2] += 1
        rows = [[s, a[0], a[1], a[2]] for s, a in sorted(agg.items(), key=lambda x: -x[1][0])]
        return Section("Top sites" if limit else "Sites", ["Site", "Events", "Error level or above", "Firewalls reporting"],
                       rows[:limit] if limit else rows)

    def incidents(self, severity: str) -> Section:
        rows = self.rows("""
            SELECT i.reference, i.title, i.status, s.code AS site, COALESCE(f.name, f.devid) AS firewall,
                   i.created_at, i.closed_at,
                   (SELECT COALESCE(u.display_name, u.email) FROM incident_assignments a JOIN users u ON u.id = a.assignee_id
                     WHERE a.incident_id = i.id AND a.unassigned_at IS NULL ORDER BY a.assigned_at DESC LIMIT 1) AS owner,
                   (SELECT d.decision FROM incident_decisions d WHERE d.incident_id = i.id AND d.status = 'approved'
                     ORDER BY d.reviewed_at DESC LIMIT 1) AS verdict,
                   (SELECT a.output #>> '{submission,assessment}' FROM ai_investigations a
                     WHERE a.incident_id = i.id AND a.status = 'completed' ORDER BY a.completed_at DESC LIMIT 1) AS ai
            FROM incidents i LEFT JOIN sites s ON s.id = i.site_id LEFT JOIN firewalls f ON f.id = i.firewall_id
            WHERE i.severity = :sev AND i.created_at >= :ps AND i.created_at < :pe ORDER BY i.created_at""", sev=severity)
        return Section(f"{severity.capitalize()} incidents", ["Reference", "Title", "Status", "Site", "Firewall", "Created",
                                                              "Closed", "Owner", "Approved verdict", "AI assessment"],
                       [[r.reference, r.title, r.status, r.site or "", r.firewall or "", self.local(r.created_at),
                         self.local(r.closed_at), r.owner or "unassigned", r.verdict or "", r.ai or ""] for r in rows])

    def resolution(self) -> Section:
        created = {r.severity: r.n for r in self.rows(
            "SELECT severity, count(*) AS n FROM incidents WHERE created_at >= :ps AND created_at < :pe GROUP BY severity")}
        closed = {r.severity: r for r in self.rows("""
            SELECT severity, count(*) AS n,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM closed_at - created_at)) / 3600 AS median_h,
                   avg(extract(epoch FROM closed_at - created_at)) / 3600 AS mean_h
            FROM incidents WHERE closed_at >= :ps AND closed_at < :pe GROUP BY severity""")}
        open_now = {r.severity: r.n for r in self.rows(
            "SELECT severity, count(*) AS n FROM incidents WHERE status <> 'closed' GROUP BY severity")}
        rows = []
        for sev in SEVERITY_ORDER:
            c = closed.get(sev)
            rows.append([sev, created.get(sev, 0), c.n if c else 0, round(float(c.median_h), 1) if c else "",
                         round(float(c.mean_h), 1) if c else "", open_now.get(sev, 0)])
        verdicts = self.rows("SELECT decision, count(*) AS n FROM incident_decisions WHERE status = 'approved' "
                             "AND reviewed_at >= :ps AND reviewed_at < :pe GROUP BY decision ORDER BY decision")
        note = "Approved verdicts in the period: " + (", ".join(f"{v.decision} {v.n}" for v in verdicts) or "none") \
               + ". 'Open now' is the count when the report was generated, not at the end of the period."
        return Section("Incident resolution statistics", ["Severity", "Created", "Closed", "Median hours to close",
                                                         "Mean hours to close", "Open now"], rows, note)

    def rules(self) -> Section:
        rows = self.rows("""
            SELECT r.rule_key, r.name, r.severity, r.enabled, count(d.id) AS detections,
                   COALESCE(sum(d.event_count), 0) AS events, count(DISTINCT d.incident_id) AS incidents,
                   max(d.matched_at) AS last
            FROM detection_rules r JOIN detection_rule_versions v ON v.rule_id = r.id
            LEFT JOIN detection_results d ON d.rule_version_id = v.id AND d.matched_at >= :ps AND d.matched_at < :pe
            GROUP BY r.id ORDER BY count(d.id) DESC, r.rule_key""")
        return Section("Detection-rule statistics", ["Rule", "Name", "Severity", "Enabled", "Detections", "Matched events",
                                                    "Incidents", "Last match"],
                       [[r.rule_key, r.name, r.severity, "yes" if r.enabled else "no", r.detections, int(r.events),
                         r.incidents, self.local(r.last)] for r in rows])

    def ai_summary(self) -> Section:
        rows = self.rows("""
            SELECT status, COALESCE(output #>> '{submission,assessment}', '') AS assessment, review_status, count(*) AS n,
                   avg(extract(epoch FROM completed_at - started_at)) AS seconds,
                   COALESCE(sum(input_tokens), 0) AS tin, COALESCE(sum(output_tokens), 0) AS tout
            FROM ai_investigations WHERE created_at >= :ps AND created_at < :pe
            GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""")
        return Section("AI investigation summary", ["Status", "Assessment", "Analyst review", "Investigations",
                                                   "Mean duration (s)", "Input tokens", "Output tokens"],
                       [[r.status, r.assessment, r.review_status, r.n, round(float(r.seconds), 1) if r.seconds is not None else "",
                         int(r.tin), int(r.tout)] for r in rows],
                       "AI output is an assessment for an analyst to accept or reject. It does not change incident severity.")

    def ai_list(self) -> Section:
        rows = self.rows("""
            SELECT i.reference, a.trigger, a.status, a.output #>> '{submission,assessment}' AS assessment,
                   a.output #>> '{submission,confidence}' AS confidence, a.review_status, a.model_id,
                   extract(epoch FROM a.completed_at - a.started_at) AS seconds, a.created_at,
                   COALESCE(a.summary, a.error, '') AS text
            FROM ai_investigations a JOIN incidents i ON i.id = a.incident_id
            WHERE a.created_at >= :ps AND a.created_at < :pe ORDER BY a.created_at""")
        return Section("AI investigations", ["Incident", "Trigger", "Status", "Assessment", "Confidence", "Analyst review",
                                            "Model", "Duration (s)", "Requested", "Summary or error"],
                       [[r.reference, r.trigger, r.status, r.assessment or "", r.confidence or "", r.review_status,
                         r.model_id or "", round(float(r.seconds), 1) if r.seconds is not None else "",
                         self.local(r.created_at), r.text[:600]] for r in rows])

    def ingestion(self) -> Section:
        rows: list[list] = []
        for r in self.rows("SELECT consumer, count(*) AS shards, min(arrival_at) AS oldest, max(updated_at) AS progress "
                           "FROM stream_checkpoints WHERE NOT shard_ended GROUP BY consumer ORDER BY consumer"):
            lag = (self.now - r.oldest).total_seconds() if r.oldest else None
            rows.append([f"Stream worker: {r.consumer}", f"{r.shards} shards; last progress {self.local(r.progress)}; "
                         + (f"oldest unprocessed record {int(lag)} s old when the report was generated" if lag is not None
                            else "no record read yet")])
        if not rows:
            rows.append(["Stream workers", "No worker has recorded progress"])
        for r in self.rows("SELECT consumer, reason, count(*) AS n FROM pipeline_dead_letters "
                           "WHERE created_at >= :ps AND created_at < :pe GROUP BY 1, 2 ORDER BY 3 DESC"):
            rows.append([f"Records not processed: {r.consumer}", f"{r.n} ({r.reason})"])
        notif = self.rows("SELECT status, count(*) AS n FROM notification_records "
                          "WHERE created_at >= :ps AND created_at < :pe GROUP BY 1 ORDER BY 1")
        rows.append(["Alert notifications", ", ".join(f"{n.status} {n.n}" for n in notif) or "none"])
        reporting = set(self.stats.sum("device")) - {"(other devices)"}
        registered = {d for d, f in self.firewalls.items() if f.is_active}
        if self.stats.covered:
            rows.append(["Firewalls sending logs", f"{len(reporting)} seen; {len(registered & reporting)} of "
                         f"{len(registered)} registered firewalls"])
            silent = sorted(registered - reporting)
            if silent:
                rows.append(["Registered firewalls with no events", ", ".join(self.fw(d) for d in silent[:50])])
            unknown = sorted(reporting - set(self.firewalls))
            if unknown:
                rows.append(["Devices sending logs that are not registered", ", ".join(unknown[:50])])
        else:
            rows.append(["Firewalls sending logs", "no statistics for this period"])
        return Section("Ingestion health", ["Item", "Value"], rows)

    def archive_health(self) -> Section:
        if self.archive is None:
            return Section("Archive health", ["Item", "Value"], [],
                           self.archive_note or "Not available: archive delivery metrics are not configured for the report worker.")
        return Section("Archive health", ["Item", "Value"], self.archive, self.archive_note)

    def trend(self) -> list[Section]:
        s = self.stats
        ev = Section("Events per day by level", ["Day", "Events", *LEVEL_ORDER],
                     [[d.isoformat(), s.day_total(d), *[s.day_dim(d, "severity").get(k, 0) for k in LEVEL_ORDER]]
                      if d in s.covered else [d.isoformat(), "no statistics", *[""] * len(LEVEL_ORDER)] for d in s.days])
        tzname = self.tz.key
        det = {(r.day, r.category): r.n for r in self.rows("""
            SELECT (d.matched_at AT TIME ZONE :tz)::date AS day, r.category, count(*) AS n
            FROM detection_results d JOIN detection_rule_versions v ON v.id = d.rule_version_id
            JOIN detection_rules r ON r.id = v.rule_id WHERE d.matched_at >= :ps AND d.matched_at < :pe GROUP BY 1, 2""", tz=tzname)}
        cats = sorted({c for _, c in det})
        dsec = Section("Detections per day by rule category", ["Day", *cats],
                       [[d.isoformat(), *[det.get((d, c), 0) for c in cats]] for d in s.days])
        inc = {(r.day, r.severity): r.n for r in self.rows(
            "SELECT (created_at AT TIME ZONE :tz)::date AS day, severity, count(*) AS n FROM incidents "
            "WHERE created_at >= :ps AND created_at < :pe GROUP BY 1, 2", tz=tzname)}
        isec = Section("Incidents created per day by severity", ["Day", *SEVERITY_ORDER],
                       [[d.isoformat(), *[inc.get((d, k), 0) for k in SEVERITY_ORDER]] for d in s.days])
        return [ev, dsec, isec]

    def by_site_incidents(self) -> Section:
        rows = self.rows("""
            SELECT COALESCE(s.code, '(no site)') AS site, count(*) FILTER (WHERE i.severity = 'critical') AS critical,
                   count(*) FILTER (WHERE i.severity = 'high') AS high, count(*) AS total,
                   count(*) FILTER (WHERE i.status <> 'closed') AS open
            FROM incidents i LEFT JOIN sites s ON s.id = i.site_id
            WHERE i.created_at >= :ps AND i.created_at < :pe GROUP BY 1 ORDER BY total DESC""")
        return Section("Incidents by site", ["Site", "Critical", "High", "All incidents", "Not closed"], [list(r) for r in rows])

    def by_firewall_incidents(self) -> Section:
        rows = self.rows("""
            SELECT COALESCE(f.name, f.devid, '(no firewall)') AS fw, COALESCE(s.code, '') AS site,
                   count(*) FILTER (WHERE i.severity = 'critical') AS critical,
                   count(*) FILTER (WHERE i.severity = 'high') AS high, count(*) AS total, max(f.last_seen_at) AS seen
            FROM incidents i LEFT JOIN firewalls f ON f.id = i.firewall_id LEFT JOIN sites s ON s.id = f.site_id
            WHERE i.created_at >= :ps AND i.created_at < :pe GROUP BY 1, 2 ORDER BY total DESC""")
        return Section("Incidents by firewall", ["Firewall", "Site", "Critical", "High", "All incidents", "Firewall last seen"],
                       [[r.fw, r.site, r.critical, r.high, r.total, self.local(r.seen)] for r in rows])

    # --- assembly ---------------------------------------------------------------------------
    def build(self) -> ReportDoc:
        t = REPORT_TYPES[self.type]
        period = self.start.isoformat() if self.start == self.end else f"{self.start.isoformat()} to {self.end.isoformat()}"
        doc = ReportDoc(t.title, self.type, period, self.tz.key, self.now, demo_data=self.demo)
        inc = {r.severity: r.n for r in self.rows(
            "SELECT severity, count(*) AS n FROM incidents WHERE created_at >= :ps AND created_at < :pe GROUP BY severity")}
        total = self.stats.total()
        levels = self.stats.sum("severity")
        doc.summary = [
            ("Period", f"{period} ({self.tz.key}), whole days"),
            ("Events", total if total is not None else "no statistics for this period"),
            ("Events at error level or above", sum(levels.get(k, 0) for k in HIGH_LEVELS) if total is not None else "no statistics"),
            ("Days with event statistics", f"{len(self.stats.covered)} of {len(self.stats.days)}"),
            ("Incidents created", sum(inc.values())),
            ("Critical incidents", inc.get("critical", 0)),
            ("High incidents", inc.get("high", 0)),
        ]
        if self.type in ("daily_soc", "weekly_soc", "monthly_soc"):
            doc.sections = [self.coverage(), self.categories(), self.severity(), self.top_sites(), self.top_firewalls(),
                            self.incidents("critical"), self.incidents("high"), self.resolution(), self.rules(),
                            self.ai_summary(), self.ingestion(), self.archive_health()]
        elif self.type == "critical_incident":
            doc.sections = [self.incidents("critical"), self.resolution(), self.ai_list()]
        elif self.type == "threat_trend":
            doc.sections = [*self.trend(), self.categories(), self.rules()]
        elif self.type == "site_level":
            doc.sections = [self.top_sites(None), self.by_site_incidents(), self.coverage()]
        elif self.type == "firewall_level":
            doc.sections = [self.top_firewalls(None), self.by_firewall_incidents(), self.coverage()]
        elif self.type == "ai_investigation":
            doc.sections = [self.ai_summary(), self.ai_list()]
        return doc
