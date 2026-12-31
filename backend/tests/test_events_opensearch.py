"""Event search API on the hand-written OpenSearch stub (fake_opensearch.py). NOT a real cluster."""
from datetime import datetime, timedelta, timezone

import pytest

from fake_opensearch import FakeOpenSearch
from soc_backend.eventstore import BadCursor, OpenSearchEventStore, decode_cursor, encode_cursor
from soc_backend.opensearch import OpenSearchClient

T0 = datetime(2027, 1, 15, 8, 0, tzinfo=timezone.utc)


def seed(os_, n=25, T0=T0):
    """SYNTHETIC documents in the indexer's document shape."""
    idx = os_.indices.setdefault("soc-events-2027.01.15", {})
    for i in range(n):
        eid = f"01TEST{i:020d}"
        idx[eid] = {"event_id": eid, "@timestamp": (T0 + timedelta(seconds=i // 2)).isoformat().replace("+00:00", "Z"),
                    "device_id": f"FGTESTSN0000000{i % 2 + 1}", "src_ip": "203.0.113.50" if i % 5 == 0 else "10.1.1.10",
                    "dst_ip": "198.51.100.20", "action": "deny" if i % 3 == 0 else "accept", "event_type": "traffic",
                    "message": "SSL tunnel login failed" if i % 4 == 0 else "session closed",
                    "raw": f"synthetic raw {i}", "extra": {"k": "v"}}


@pytest.fixture
def os_():
    f = FakeOpenSearch()
    seed(f)
    return f


@pytest.fixture
def store(os_):
    return OpenSearchEventStore(OpenSearchClient("http://stub:9200", auth="none", allow_insecure=True, transport=os_.transport))


@pytest.fixture
def analyst(env, users, store):
    env.app.state.event_store = store
    return users.analyst


def window(**kw):
    return {"start": T0.isoformat(), "end": (T0 + timedelta(hours=1)).isoformat(), **kw}


def test_search_is_time_bounded_sorted_and_omits_raw(analyst, os_):
    c = analyst
    r = c.get("/events/search", params=window(limit=10))
    assert r.status_code == 200, r.text
    body = r.json()
    ids = [e["event_id"] for e in body["items"]]
    assert len(ids) == 10 and ids == sorted(ids, reverse=True) and body["backend"] == "opensearch" and body["next_cursor"]
    assert all("raw" not in e and "extra" not in e for e in body["items"])
    q = os_.searches[-1]
    assert q["size"] == 11 and q["track_total_hits"] is False and q["query"]["bool"]["filter"][0]["range"]["@timestamp"]


def test_cursor_pagination_returns_every_event_exactly_once(analyst):
    c = analyst
    seen, cursor, pages = [], None, 0
    while True:
        r = c.get("/events/search", params=window(limit=7, **({"cursor": cursor} if cursor else {}))).json()
        seen += [e["event_id"] for e in r["items"]]
        pages += 1
        cursor = r["next_cursor"]
        if not cursor:
            break
    assert pages == 4 and len(seen) == len(set(seen)) == 25 and seen == sorted(seen, reverse=True)


def test_filters_and_text_search(analyst, os_):
    c = analyst
    get = lambda **kw: c.get("/events/search", params=window(limit=200, **kw)).json()["items"]
    assert len(get(devid="FGTESTSN00000001")) == 13 and len(get(srcip="203.0.113.50")) == 5
    assert len(get(action="deny", srcip="203.0.113.50")) == 2 and len(get(text="login failed")) == 7
    assert len(get(text="failed login")) == 7 and get(text="nomatch") == []
    assert get(start=(T0 + timedelta(seconds=10)).isoformat())[-1]["event_id"].endswith("20")
    # text is passed as data in a match query, never as query syntax
    c.get("/events/search", params=window(text='message:* OR _exists_:raw'))
    assert os_.searches[-1]["query"]["bool"]["must"] == [{"match": {"message": {"query": "message:* OR _exists_:raw", "operator": "and"}}}]


def test_event_detail_includes_the_original_message(analyst):
    c = analyst
    r = c.get("/events/01TEST00000000000000000003")
    assert r.status_code == 200 and r.json()["raw"] == "synthetic raw 3"
    assert c.get("/events/01TEST99999999999999999999").status_code == 404


def test_tampered_cursor_is_rejected(analyst):
    c = analyst
    for bad in ("not-base64!", encode_cursor([1])[:-2], "W3siJHdoZXJlIjoxfSwieCJd"):
        assert c.get("/events/search", params=window(cursor=bad)).status_code == 422
    with pytest.raises(BadCursor):
        decode_cursor(encode_cursor([True, "x"]))
    assert decode_cursor(encode_cursor([1800000000000, "01TEST"])) == [1800000000000, "01TEST"]


def test_cluster_failure_is_a_503_without_internal_details(analyst, os_):
    c = analyst
    os_.fail_requests = [503]
    r = c.get("/events/search", params=window())
    assert r.status_code == 503 and r.json()["error"]["code"] == "event_store_unavailable"
    assert "stub" not in r.text and "HTTP 503" not in r.text
    os_.fail_requests = [0]
    assert c.get("/events/search", params=window()).status_code == 503


def test_search_still_requires_permission(analyst, users, env):
    assert users.nobody.get("/events/search", params=window()).status_code == 403
    assert env.client().get("/api/v1/events/search", params=window()).status_code == 401


def test_dashboard_and_health_report_the_event_store(analyst, os_):
    os_.indices.clear()
    seed(os_, T0=datetime.now(timezone.utc) - timedelta(minutes=30))
    c = analyst
    m = c.get("/dashboard/summary").json()
    assert m["event_metrics_status"] == "available" and m["event_metrics"]["events"] == 25
    assert m["event_metrics"]["by_action"] == {"accept": 16, "deny": 9} and m["event_metrics"]["by_event_type"] == {"traffic": 25}
    assert sum(m["event_metrics"]["per_hour"].values()) == 25
    os_.fail_requests = [503]
    m = c.get("/dashboard/summary").json()
    assert m["event_metrics"] is None and m["event_metrics_status"].startswith("unavailable")
