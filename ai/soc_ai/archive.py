"""Historical evidence from the S3 raw archive through Amazon Athena (up to the archive retention).

The model never writes SQL. One fixed statement is built here; the only parts taken from a
tool call are values that were validated first (device serial, time range, a plain search
string, page position), and they are passed as Athena execution parameters.

STATUS: exercised against a hand-written Athena stub only. NOT TESTED against Amazon Athena.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone

SAFE_DEVID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SAFE_TEXT = re.compile(r"^[A-Za-z0-9 ._:/@=,-]{3,128}$")
_IDENT = re.compile(r"^[a-z0-9_]{1,128}$")


class ArchiveError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _q(value: str) -> str:
    """Athena execution parameters are SQL literals; values are validated before they get here."""
    return "'" + value.replace("'", "''") + "'"


def partition_predicate(start: datetime, end: datetime) -> str:
    """Hourly partitions covering [start, end + 1 h): Firehose files land shortly after receipt.
    Built only from datetimes, so it contains digits and fixed keywords."""
    start = start.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    last = (end.astimezone(timezone.utc) + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    days: dict[tuple[int, int, int], list[int]] = {}
    cur = start
    while cur <= last:
        days.setdefault((cur.year, cur.month, cur.day), []).append(cur.hour)
        cur += timedelta(hours=1)
    parts = [f"(year = '{y:04d}' AND month = '{m:02d}' AND day = '{d:02d}' AND hour BETWEEN '{min(h):02d}' AND '{max(h):02d}')"
             for (y, m, d), h in sorted(days.items())]
    return "(" + " OR ".join(parts) + ")"


class AthenaArchive:
    def __init__(self, athena, *, database: str, workgroup: str, table: str = "raw_events",
                 timeout: float = 60.0, poll: float = 1.0, sleep=time.sleep, clock=time.monotonic) -> None:
        if not _IDENT.match(database) or not _IDENT.match(table):
            raise ValueError("database and table must be plain identifiers")
        self.athena, self.database, self.table, self.workgroup = athena, database, table, workgroup
        self.timeout, self.poll, self._sleep, self._clock = timeout, poll, sleep, clock

    def build(self, *, devid: str, start: datetime, end: datetime, contains: str | None, limit: int,
              before: tuple[str, str] | None) -> tuple[str, list[str]]:
        if not SAFE_DEVID.match(devid):
            raise ArchiveError("invalid_argument", "devid has characters that are not allowed")
        if contains is not None and not SAFE_TEXT.match(contains):
            raise ArchiveError("invalid_argument", "contains allows letters, digits, space and . _ : / @ = , - (3-128 chars)")
        # Identifiers come from configuration and are validated at start-up; every value is a bound parameter.
        sql = (f'SELECT event_id, recv_ts, faz_id, peer_ip, devid, raw FROM "{self.database}"."{self.table}" '  # nosec B608
               f"WHERE {partition_predicate(start, end)} AND recv_ts >= ? AND recv_ts < ? AND devid = ?")
        params = [_q(_iso(start)), _q(_iso(end)), _q(devid)]
        if contains is not None:
            sql += " AND strpos(raw, ?) > 0"
            params.append(_q(contains))
        if before is not None:
            sql += " AND (recv_ts < ? OR (recv_ts = ? AND event_id < ?))"
            params += [_q(before[0]), _q(before[0]), _q(before[1])]
        sql += f" ORDER BY recv_ts DESC, event_id DESC LIMIT {int(limit)}"
        return sql, params

    def query(self, *, devid: str, start: datetime, end: datetime, contains: str | None = None, limit: int = 50,
              before: tuple[str, str] | None = None) -> dict:
        sql, params = self.build(devid=devid, start=start, end=end, contains=contains, limit=limit, before=before)
        try:
            qid = self.athena.start_query_execution(
                QueryString=sql, QueryExecutionContext={"Database": self.database}, WorkGroup=self.workgroup,
                ExecutionParameters=params)["QueryExecutionId"]
        except Exception as e:
            raise ArchiveError("archive_unavailable", f"query could not be started: {type(e).__name__}") from e
        deadline = self._clock() + self.timeout
        while True:
            try:
                ex = self.athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]
            except Exception as e:
                raise ArchiveError("archive_unavailable", f"query status unavailable: {type(e).__name__}") from e
            state = ex["Status"]["State"]
            if state == "SUCCEEDED":
                break
            if state in ("FAILED", "CANCELLED"):
                reason = str(ex["Status"].get("StateChangeReason", ""))[:200]
                code = "scan_limit_exceeded" if "bytes scanned limit" in reason.lower() else "archive_query_failed"
                raise ArchiveError(code, reason or state)
            if self._clock() >= deadline:
                try:
                    self.athena.stop_query_execution(QueryExecutionId=qid)
                except Exception:
                    pass
                raise ArchiveError("timeout", f"archive query did not finish in {self.timeout:.0f} s and was cancelled")
            self._sleep(self.poll)
        rows: list[dict] = []
        token, first = None, True
        while len(rows) < limit:
            kw = {"QueryExecutionId": qid, "MaxResults": min(1000, limit + 1)}
            if token:
                kw["NextToken"] = token
            page = self.athena.get_query_results(**kw)
            cols = [c["Name"] for c in page["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]]
            data = page["ResultSet"]["Rows"]
            if first:
                data, first = data[1:], False          # the first row of the first page repeats the column names
            for r in data:
                rows.append({c: d.get("VarCharValue") for c, d in zip(cols, r["Data"])})
            token = page.get("NextToken")
            if not token:
                break
        stats = ex.get("Statistics", {})
        return {"rows": rows[:limit], "bytes_scanned": stats.get("DataScannedInBytes"),
                "query_execution_id": qid}
