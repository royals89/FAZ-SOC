"""When a report schedule is due. Cron expressions are evaluated in the schedule's own time zone."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter


class BadSchedule(ValueError):
    pass


def latest_occurrence(cron_expression: str, tz_name: str, now: datetime) -> datetime:
    """The most recent time at or before `now` that the schedule should have fired (UTC)."""
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise BadSchedule(f"unknown time zone {tz_name!r}") from e
    if not croniter.is_valid(cron_expression):
        raise BadSchedule(f"invalid cron expression {cron_expression!r}")
    # get_prev is strictly earlier than its start, so start one second late to include `now` itself.
    occurrence = croniter(cron_expression, now.astimezone(tz) + timedelta(seconds=1)).get_prev(datetime)
    return occurrence.astimezone(timezone.utc)


def due(cron_expression: str, tz_name: str, after: datetime, now: datetime) -> datetime | None:
    """The occurrence to run now, or None. Only the latest missed occurrence is run: after an outage the
    worker produces one report per schedule, not one for every missed day."""
    occurrence = latest_occurrence(cron_expression, tz_name, now)
    return occurrence if occurrence > after else None
