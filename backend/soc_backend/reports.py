"""Report catalogue and request validation, shared by the API (which accepts requests) and the report
worker (which produces the files)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

MAX_PERIOD_DAYS = 92
FORMATS = {"pdf": "application/pdf", "csv": "text/csv; charset=utf-8",
           "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


@dataclass(frozen=True)
class ReportType:
    key: str
    title: str
    period: str          # default period: day | week | month | days7 | days30


REPORT_TYPES = {t.key: t for t in (
    ReportType("daily_soc", "Daily SOC report", "day"),
    ReportType("weekly_soc", "Weekly SOC report", "week"),
    ReportType("monthly_soc", "Monthly SOC report", "month"),
    ReportType("critical_incident", "Critical incident report", "days7"),
    ReportType("threat_trend", "Threat trend report", "days30"),
    ReportType("site_level", "Site-level report", "days7"),
    ReportType("firewall_level", "Firewall-level report", "days7"),
    ReportType("ai_investigation", "AI investigation report", "days7"),
)}
ALLOWED_PARAMETERS = {"from", "to"}


class BadReportRequest(ValueError):
    pass


def validate_parameters(report_type: str, parameters: dict) -> dict:
    """Accepts {} or {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"} (inclusive whole days). Returns a clean copy."""
    if report_type not in REPORT_TYPES:
        raise BadReportRequest(f"unknown report type; expected one of {', '.join(sorted(REPORT_TYPES))}")
    if not isinstance(parameters, dict) or set(parameters) - ALLOWED_PARAMETERS:
        raise BadReportRequest("parameters may contain only 'from' and 'to'")
    if not parameters:
        return {}
    if set(parameters) != {"from", "to"}:
        raise BadReportRequest("give both 'from' and 'to', or neither")
    try:
        start, end = date.fromisoformat(str(parameters["from"])), date.fromisoformat(str(parameters["to"]))
    except ValueError as e:
        raise BadReportRequest("'from' and 'to' must be dates in the form YYYY-MM-DD") from e
    if end < start:
        raise BadReportRequest("'to' is before 'from'")
    if (end - start).days + 1 > MAX_PERIOD_DAYS:
        raise BadReportRequest(f"a report covers at most {MAX_PERIOD_DAYS} days")
    return {"from": start.isoformat(), "to": end.isoformat()}


def period_days(report_type: str, parameters: dict, now: datetime, tz: ZoneInfo) -> tuple[date, date]:
    """First and last calendar day (inclusive, in tz) the report covers. Defaults end yesterday: only
    complete days are reported."""
    if parameters.get("from"):
        return date.fromisoformat(parameters["from"]), date.fromisoformat(parameters["to"])
    yesterday = now.astimezone(tz).date() - timedelta(days=1)
    kind = REPORT_TYPES[report_type].period
    if kind == "day":
        return yesterday, yesterday
    if kind == "month":                                  # the previous calendar month
        last = now.astimezone(tz).date().replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    n = {"week": 7, "days7": 7, "days30": 30}[kind]
    return yesterday - timedelta(days=n - 1), yesterday


def day_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """[start, end) of a calendar day in tz, as aware datetimes (handles daylight-saving changes)."""
    return datetime.combine(day, time.min, tz), datetime.combine(day + timedelta(days=1), time.min, tz)
