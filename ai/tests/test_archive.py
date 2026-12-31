"""Archive queries. StubAthena is a HAND-WRITTEN STUB: it checks the request shape and returns
canned rows. It does not execute SQL and proves nothing about Amazon Athena."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from conftest import DEV, NOW, iso

from soc_ai.archive import ArchiveError, AthenaArchive, partition_predicate
from soc_ai.tools import Scope, ToolBox


class StubAthena:
    def __init__(self, rows=(), states=("RUNNING", "SUCCEEDED"), reason=""):
        self.rows, self.states, self.reason = list(rows), list(states), reason
        self.started, self.stopped = [], []

    def start_query_execution(self, **kw):
        assert set(kw) == {"QueryString", "QueryExecutionContext", "WorkGroup", "ExecutionParameters"}
        assert kw["QueryString"].count("?") == len(kw["ExecutionParameters"])
        self.started.append(kw)
        return {"QueryExecutionId": "q-1"}

    def get_query_execution(self, QueryExecutionId):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return {"QueryExecution": {"Status": {"State": state, "StateChangeReason": self.reason},
                                   "Statistics": {"DataScannedInBytes": 123456}}}

    def stop_query_execution(self, QueryExecutionId):
        self.stopped.append(QueryExecutionId)

    def get_query_results(self, **kw):
        cols = ["event_id", "recv_ts", "faz_id", "peer_ip", "devid", "raw"]
        data = [{"Data": [{"VarCharValue": c} for c in cols]}]
        data += [{"Data": [{"VarCharValue": r[c]} if r.get(c) is not None else {} for c in cols]} for r in self.rows]
        return {"ResultSet": {"Rows": data, "ResultSetMetadata": {"ColumnInfo": [{"Name": c} for c in cols]}}}


def rows(n, start=NOW - timedelta(days=30)):
    return [{"event_id": f"01AR{i:022d}", "recv_ts": iso(start - timedelta(seconds=i)), "faz_id": "faz-test",
             "peer_ip": "10.10.1.10", "devid": DEV,
             "raw": f'logid="0101039426" type="event" subtype="vpn" devid="{DEV}" remip=203.0.113.50 user="u{i}" action="ssl-login-fail"'}
            for i in range(n)]


def test_partition_predicate_covers_the_range_plus_one_hour_and_is_built_from_digits_only():
    p = partition_predicate(datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc), datetime(2027, 1, 1, 1, 10, tzinfo=timezone.utc))
    assert p == ("((year = '2026' AND month = '12' AND day = '31' AND hour BETWEEN '22' AND '23') OR "
                 "(year = '2027' AND month = '01' AND day = '01' AND hour BETWEEN '00' AND '02'))")


def test_statement_is_fixed_and_values_travel_as_parameters():
    a = AthenaArchive(StubAthena(), database="soc_archive", workgroup="soc")
    sql, params = a.build(devid=DEV, start=NOW - timedelta(hours=2), end=NOW, contains="srcip=203.0.113.7", limit=10,
                          before=("2027-01-15T11:00:00.000Z", "01AR0000000000000000000001"))
    assert sql.startswith('SELECT event_id, recv_ts, faz_id, peer_ip, devid, raw FROM "soc_archive"."raw_events" WHERE ((year = ')
    assert sql.endswith("ORDER BY recv_ts DESC, event_id DESC LIMIT 10") and DEV not in sql and "203.0.113.7" not in sql
    assert params == ["'2027-01-15T10:00:00.000Z'", "'2027-01-15T12:00:00.000Z'", f"'{DEV}'", "'srcip=203.0.113.7'",
                      "'2027-01-15T11:00:00.000Z'", "'2027-01-15T11:00:00.000Z'", "'01AR0000000000000000000001'"]


@pytest.mark.parametrize("kw", [
    {"devid": "x' OR '1'='1"}, {"devid": DEV, "contains": "a'; DROP TABLE raw_events; --"},
    {"devid": DEV, "contains": "x) OR (1=1"}, {"devid": DEV, "contains": 'a"b'}])
def test_values_that_could_alter_the_statement_are_rejected(kw):
    a = AthenaArchive(StubAthena(), database="soc_archive", workgroup="soc")
    with pytest.raises(ArchiveError) as e:
        a.build(start=NOW - timedelta(hours=1), end=NOW, limit=5, before=None, **{"contains": None, **kw})
    assert e.value.code == "invalid_argument"
    with pytest.raises(ValueError):
        AthenaArchive(StubAthena(), database='soc"; DROP', workgroup="soc")


def test_query_returns_rows_and_scan_size(world):
    stub = StubAthena(rows(3))
    a = AthenaArchive(stub, database="soc_archive", workgroup="soc-wg", poll=0, sleep=lambda s: None)
    r = a.query(devid=DEV, start=NOW - timedelta(days=30, hours=1), end=NOW - timedelta(days=30) + timedelta(minutes=1), limit=10)
    assert len(r["rows"]) == 3 and r["bytes_scanned"] == 123456
    assert stub.started[0]["WorkGroup"] == "soc-wg" and stub.started[0]["QueryExecutionContext"] == {"Database": "soc_archive"}


def test_slow_query_is_cancelled_and_failures_are_classified():
    t = [0.0]
    stub = StubAthena(states=["RUNNING"])
    a = AthenaArchive(stub, database="d", workgroup="w", timeout=5, poll=1, sleep=lambda s: t.__setitem__(0, t[0] + s),
                      clock=lambda: t[0])
    with pytest.raises(ArchiveError) as e:
        a.query(devid=DEV, start=NOW - timedelta(hours=1), end=NOW)
    assert e.value.code == "timeout" and stub.stopped == ["q-1"]
    a = AthenaArchive(StubAthena(states=["FAILED"], reason="Query exhausted resources: Bytes scanned limit was exceeded"),
                      database="d", workgroup="w")
    with pytest.raises(ArchiveError) as e:
        a.query(devid=DEV, start=NOW - timedelta(hours=1), end=NOW)
    assert e.value.code == "scan_limit_exceeded"


def test_historical_tool_parses_archive_rows_paginates_and_bounds_the_range(world):
    stub = StubAthena(rows(4))
    box = ToolBox(scope=Scope(world.investigation_id, world.incident_id), data=world.data, events=world.events,
                  archive=AthenaArchive(stub, database="soc_archive", workgroup="soc", poll=0, sleep=lambda s: None),
                  now=lambda: NOW)
    day = {"start": iso(NOW - timedelta(days=30, hours=2)), "end": iso(NOW - timedelta(days=30) + timedelta(hours=1))}
    r = box.call("query_historical_events", {**day, "devid": DEV, "limit": 3})
    assert r["ok"] and r["data"]["source"] == "archive" and r["data"]["bytes_scanned"] == 123456
    ev = r["data"]["events"]
    assert len(ev) == 3 and ev[0]["event_type"] == "event" and ev[0]["user"] == "u0" and ev[0]["device_id"] == DEV
    assert "raw" not in json.dumps(ev) and {e["event_id"] for e in ev} <= box.seen_events
    assert stub.started[0]["QueryString"].endswith("LIMIT 4")                      # one extra row tells whether more exist
    nxt = box.call("query_historical_events", {**day, "devid": DEV, "limit": 3, "cursor": r["data"]["next_cursor"]})
    assert nxt["ok"] and "(recv_ts < ? OR (recv_ts = ? AND event_id < ?))" in stub.started[1]["QueryString"]
    assert stub.started[1]["ExecutionParameters"][-1] == "'01AR0000000000000000000002'"

    too_wide = box.call("query_historical_events", {"start": iso(NOW - timedelta(days=5)), "end": iso(NOW), "devid": DEV})
    assert too_wide["error"]["code"] == "invalid_arguments" and "at most" in too_wide["error"]["message"]
    too_old = box.call("query_historical_events", {"start": iso(NOW - timedelta(days=120)),
                                                   "end": iso(NOW - timedelta(days=120) + timedelta(hours=1)), "devid": DEV})
    assert too_old["error"]["code"] == "out_of_retention"
    bad = box.call("query_historical_events", {**day, "devid": DEV, "contains": "x' OR 1=1 --"})
    assert bad["ok"] is False and bad["error"]["code"] == "invalid_argument" and len(stub.started) == 2
    box.close()
