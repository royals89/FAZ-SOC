"""Daily event statistics.

The search store keeps 7 days. Each day, counts for the previous complete days are copied into
PostgreSQL (aggregates only, a few hundred rows a day) so weekly and monthly reports have numbers.
A day that was never copied is reported as "no statistics", never as zero.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from soc_backend.models import EventDailyStat
from soc_backend.reports import day_bounds

log = logging.getLogger("soc.reports")
INDEX_PATTERN = "soc-events-*"
MAX_DEVICES = 1000
NOT_SET = "(not set)"            # events whose log line carries no such field are counted, not dropped


class StatsUnavailable(Exception):
    pass


def _iso(dt: datetime) -> str:
    return dt.astimezone(ZoneInfo("UTC")).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def compute_day(client, day: date, tz: ZoneInfo) -> list[tuple[str, str, int]]:
    """Counts for one calendar day from the search store. Raises instead of returning a partial answer."""
    start, end = day_bounds(day, tz)
    body = {
        "size": 0, "track_total_hits": True, "timeout": "60s",
        "query": {"bool": {"filter": [{"range": {"@timestamp": {"gte": _iso(start), "lt": _iso(end)}}}]}},
        "aggs": {
            "severity": {"terms": {"field": "severity", "size": 20, "missing": NOT_SET}},
            "action": {"terms": {"field": "action", "size": 50, "missing": NOT_SET}},
            "type": {"terms": {"field": "event_type", "size": 20},
                     "aggs": {"sub": {"terms": {"field": "event_subtype", "size": 50}}}},
            "device": {"terms": {"field": "device_id", "size": MAX_DEVICES},
                       "aggs": {"severity": {"terms": {"field": "severity", "size": 20}}}},
        },
    }
    try:
        res = client.request("POST", f"/{INDEX_PATTERN}/_search", body=body,
                             params={"ignore_unavailable": "true", "allow_no_indices": "true"})
    except Exception as e:
        raise StatsUnavailable(f"{type(e).__name__}: {e}") from e
    shards = res.get("_shards", {})
    if res.get("timed_out") or shards.get("failed"):
        raise StatsUnavailable("the search store returned a partial answer")
    aggs = res.get("aggregations") or {}
    rows: list[tuple[str, str, int]] = [("total", "events", int(res["hits"]["total"]["value"]))]

    def buckets(name, src=aggs):
        return (src.get(name) or {}).get("buckets", [])

    rows += [("severity", str(b["key"]), b["doc_count"]) for b in buckets("severity")]
    rows += [("action", str(b["key"])[:160], b["doc_count"]) for b in buckets("action")]
    for t in buckets("type"):
        rows.append(("event_type", str(t["key"]), t["doc_count"]))
        rows += [("subtype", f"{t['key']}/{s['key']}"[:160], s["doc_count"]) for s in buckets("sub", t)]
    for d in buckets("device"):
        rows.append(("device", str(d["key"])[:160], d["doc_count"]))
        rows += [("device_severity", f"{d['key']}|{s['key']}"[:160], s["doc_count"]) for s in buckets("severity", d)]
    if (aggs.get("device") or {}).get("sum_other_doc_count"):
        rows.append(("device", "(other devices)", aggs["device"]["sum_other_doc_count"]))
    return rows


def ensure_days(factory: sessionmaker, client, tz: ZoneInfo, now: datetime, retention_days: int) -> list[date]:
    """Copy statistics for complete days that are still safely inside the search window. Returns the days added."""
    today = now.astimezone(tz).date()
    # Indices are deleted by age; the two oldest days of the window may already be partly gone.
    candidates = [today - timedelta(days=n) for n in range(1, max(2, retention_days - 1))]
    added = []
    with factory() as db:
        have = set(db.scalars(select(EventDailyStat.day).where(
            EventDailyStat.dimension == "total", EventDailyStat.day.in_(candidates))))
    for day in sorted(set(candidates) - have):
        rows = compute_day(client, day, tz)
        with factory() as db, db.begin():
            db.execute(insert(EventDailyStat).on_conflict_do_nothing(), [
                {"day": day, "dimension": d, "key": k, "events": n} for d, k, n in rows])
        added.append(day)
        log.info("daily statistics stored for %s (%d rows)", day, len(rows))
    return added


class Stats:
    """Statistics for a period, read from PostgreSQL."""

    def __init__(self, db: Session, start: date, end: date) -> None:
        self.start, self.end = start, end
        self.by_day: dict[date, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(dict))
        for r in db.execute(text("SELECT day, dimension, key, events FROM event_daily_stats "
                                 "WHERE day BETWEEN :s AND :e"), {"s": start, "e": end}):
            self.by_day[r.day][r.dimension][r.key] = int(r.events)
        self.days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
        self.covered = [d for d in self.days if "total" in self.by_day.get(d, {})]
        self.missing = [d for d in self.days if d not in self.covered]

    def day_total(self, day: date) -> int | None:
        return self.by_day[day]["total"]["events"] if day in self.covered else None

    def total(self) -> int | None:
        return sum(self.day_total(d) for d in self.covered) if self.covered else None

    def sum(self, dimension: str) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for d in self.covered:
            for k, n in self.by_day[d].get(dimension, {}).items():
                out[k] += n
        return dict(out)

    def day_dim(self, day: date, dimension: str) -> dict[str, int]:
        return self.by_day[day].get(dimension, {}) if day in self.covered else {}
