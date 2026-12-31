"""The same indexer, set-up and search code against a REAL OpenSearch node.

Two optional throwaway LOCAL nodes (never a shared or production cluster):
  SOC_TEST_OPENSEARCH_URL          security plugin disabled, e.g. http://127.0.0.1:19200  -> indexing and search tests
  SOC_TEST_OPENSEARCH_SECURE_URL   security plugin enabled (demo configuration), with
  SOC_TEST_OPENSEARCH_ADMIN_PASSWORD_FILE                                               -> access-role test
Without them these tests are reported as skipped and OpenSearch behaviour stays covered by the stub only. SYNTHETIC events. Every index this file creates is deleted afterwards."""
import json
import os
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from helpers import T0, deny, ips, line, vpn_fail
from soc_backend.eventstore import EventQuery, OpenSearchEventStore
from soc_backend.opensearch import OpenSearchClient, OpenSearchError
from soc_workers import runtime
from soc_workers.indexer import setup
from soc_workers.indexer.mapping import ISM_POLICY_ID, TEMPLATE_NAME, retention_policy
from soc_workers.indexer.worker import Indexer, TemplateMissing
from soc_workers.stream import Batch

URL = os.environ.get("SOC_TEST_OPENSEARCH_URL")
needs_node = pytest.mark.skipif(not URL, reason="SOC_TEST_OPENSEARCH_URL not set: real-OpenSearch tests NOT RUN")
START = datetime.fromtimestamp(T0, tz=timezone.utc)


def wipe(c):
    c.request("DELETE", "/soc-events-*", ok=(200, 404))
    for path in (f"/_index_template/{TEMPLATE_NAME}", f"/_plugins/_ism/policies/{ISM_POLICY_ID}"):
        c.request("DELETE", path, ok=(200, 404))


@pytest.fixture
def client():
    c = OpenSearchClient(URL, auth="none", allow_insecure=True, timeout=30)
    assert "localhost" in URL or "127.0.0.1" in URL, "refusing to run against a non-local OpenSearch"
    wipe(c)
    yield c
    wipe(c)


def batch(lines):
    return Batch("shardId-0", [(str(100 + i), ln) for i, ln in enumerate(lines)], str(100 + len(lines)), None, None)


def ready(c, n):
    c.request("POST", "/soc-events-*/_refresh")
    return c.request("POST", "/soc-events-*/_search", body={"size": 0, "track_total_hits": True})["hits"]["total"]["value"] == n


@needs_node
def test_setup_is_accepted_and_repeatable(client):
    setup.apply_template(client, 1, 0)
    assert setup.apply_retention(client, 7) == "created" and setup.apply_retention(client, 7) == "updated"
    t = client.request("GET", f"/_index_template/{TEMPLATE_NAME}")["index_templates"][0]["index_template"]
    assert t["index_patterns"] == ["soc-events-*"] and str(t["template"]["mappings"]["dynamic"]).lower() == "false"
    p = client.request("GET", f"/_plugins/_ism/policies/{ISM_POLICY_ID}")["policy"]
    assert p["states"][0]["transitions"][0]["conditions"]["min_index_age"] == "7d"
    assert p["ism_template"][0]["index_patterns"] == ["soc-events-*"]


@needs_node
def test_index_search_paginate_and_get_on_a_real_node(client, factory, sql):
    ix = Indexer(client, runtime.DeadLetters(factory, "indexer"), sleep=lambda s: None)
    with pytest.raises(TemplateMissing):
        ix.check_template()
    setup.apply_template(client, 1, 0)
    setup.apply_retention(client, 7)
    ix.check_template()
    lines = [line(vpn_fail(user=f"u{i}") + ' msg="SSL tunnel login failed"', at=i) for i in range(30)]
    lines += [line(deny(port=2000 + i) + ' customfield="x{i}"'.replace("{i}", str(i)), at=40 + i) for i in range(20)]
    lines += [line(ips() + ' srcport=4444 dstport=80', at=70)]
    lines += [b"not an envelope"]
    ix.handle(batch(lines))
    ix.handle(batch(lines))                                             # replay
    assert ix.stats["rejected"] == 0, sql("SELECT error FROM pipeline_dead_letters WHERE reason = 'index_rejected'")
    assert ready(client, 51)                                            # no duplicates
    assert sql("SELECT reason, count(*) FROM pipeline_dead_letters GROUP BY 1") == [("bad_envelope", 2)]

    # the daily index got the template: nothing was mapped dynamically, managed by the retention policy
    idx = "soc-events-2027.01.15"
    mapping = client.request("GET", f"/{idx}/_mapping")[idx]["mappings"]
    assert str(mapping["dynamic"]).lower() == "false" and mapping["properties"]["src_ip"]["type"] == "ip"
    assert "customfield" not in json.dumps(mapping) and mapping["properties"]["extra"]["enabled"] is False
    deadline = time.time() + 90
    managed = None
    while time.time() < deadline and not managed:
        managed = client.request("GET", f"/_plugins/_ism/explain/{idx}").get(idx, {}).get("index.plugins.index_state_management.policy_id")
        managed or time.sleep(3)
    assert managed == ISM_POLICY_ID

    store = OpenSearchEventStore(client)
    assert store.healthy() == (True, "ok")
    q = lambda **kw: EventQuery(start=START, end=START + timedelta(hours=1), **kw)
    seen, cursor, pages = [], None, 0
    while True:
        r = store.search(q(limit=12, cursor=cursor))
        seen += [e["event_id"] for e in r["items"]]
        pages += 1
        cursor = r["next_cursor"]
        if not cursor:
            break
    assert pages == 5 and len(seen) == len(set(seen)) == 51 and seen == sorted(seen, reverse=True)
    assert all("raw" not in e and "extra" not in e for e in r["items"])
    assert len(store.search(q(limit=100, srcip="203.0.113.9"))["items"]) == 20             # deny() source
    assert len(store.search(q(limit=100, action="deny", devid="FGTESTSN00000001"))["items"]) == 20
    assert len(store.search(q(limit=100, text="login failed"))["items"]) == 30
    # event-type filter used by the AI evidence tools (security events = everything but traffic)
    sec = store.search(q(limit=100, event_types=("utm", "event", "anomaly")))["items"]
    assert len(sec) == 31 and {e["event_type"] for e in sec} == {"utm", "event"}
    assert len(store.search(q(limit=100, event_types=("traffic",)))["items"]) == 20
    assert store.search(q(limit=100, text="message:* OR _exists_:raw"))["items"] == []   # syntax is not interpreted
    assert len(store.search(EventQuery(start=START + timedelta(seconds=40), end=START + timedelta(seconds=60), limit=100))["items"]) == 20
    one = store.get(seen[0])
    assert one["event_id"] == seen[0] and one["raw"].startswith("logid=") and one["threat"]["attack"] == "Test.Signature.Name"
    assert store.get("01TEST99999999999999999999") is None
    m = store.metrics(START + timedelta(hours=1))
    assert m["events"] == 51 and m["by_action"]["deny"] == 20 and sum(m["per_hour"].values()) == 51
    # the raw message and unmapped keys are stored but not searchable (a value that only exists there finds nothing)
    for needle in ("x3", "customfield", "raw:*", "extra.customfield:x3"):
        hits = client.request("POST", "/soc-events-*/_search", body={"query": {"query_string": {"query": needle}}})
        assert hits["hits"]["hits"] == [], needle
    stored = client.request("POST", "/soc-events-*/_search", body={"size": 1, "query": {"term": {"dst_port": 2003}}})
    assert stored["hits"]["hits"][0]["_source"]["extra"] == {"customfield": "x3"}


@needs_node
def test_malformed_values_do_not_reject_the_document(client, factory, sql):
    setup.apply_template(client, 1, 0)
    ix = Indexer(client, runtime.DeadLetters(factory, "indexer"), sleep=lambda s: None)
    raw = 'logid="0000000013" type="traffic" devid="FGTESTSN00000001" srcip=not-an-ip dstip=198.51.100.1 dstport=99999999999 sentbyte=abc action="deny"'
    ix.handle(batch([line(raw)]))
    assert ix.stats["indexed"] == 1 and ix.stats["rejected"] == 0 and ready(client, 1)


@needs_node
def test_client_reports_errors_from_a_real_node(client):
    with pytest.raises(OpenSearchError) as e:
        client.request("POST", "/soc-events-*/_search", body={"query": {"no_such_query": {}}})
    assert e.value.status == 400 and not e.value.retryable and "no_such_query" in str(e.value)
    dead = OpenSearchClient("http://127.0.0.1:9", auth="none", allow_insecure=True, timeout=2)
    with pytest.raises(OpenSearchError) as e:
        dead.request("GET", "/")
    assert e.value.retryable and OpenSearchEventStore(dead).healthy() == (False, "unreachable")


# --- access roles on a real node with the security plugin enabled --------------------------------------
SECURE_URL = os.environ.get("SOC_TEST_OPENSEARCH_SECURE_URL")
ADMIN_PW_FILE = os.environ.get("SOC_TEST_OPENSEARCH_ADMIN_PASSWORD_FILE")
INDEXER_ARN = "arn:aws:iam::111122223333:role/soc-test-opensearch-indexer"      # synthetic
READER_ARN = "arn:aws:iam::111122223333:role/soc-test-backend"                 # synthetic


class _BasicAuthLocal(httpx.HTTPTransport):
    """TEST ONLY: password login to a local node with a self-signed demo certificate. Production uses SigV4
    with IAM roles and verified TLS; password users are disabled on the AWS domain."""

    def __init__(self, user, password):
        super().__init__(verify=False)
        self._auth = httpx.BasicAuth(user, password)

    def handle_request(self, request):
        request.headers["Authorization"] = self._auth._auth_header
        return super().handle_request(request)


def _as(user, password):
    return OpenSearchClient(SECURE_URL, auth="none", timeout=30, transport=_BasicAuthLocal(user, password))


@pytest.mark.skipif(not (SECURE_URL and ADMIN_PW_FILE), reason="secured OpenSearch test node not configured: role tests NOT RUN")
def test_access_roles_grant_exactly_what_each_function_needs(factory, sql):
    import secrets
    assert "127.0.0.1" in SECURE_URL or "localhost" in SECURE_URL
    admin = _as("admin", open(ADMIN_PW_FILE).read().strip())
    wipe(admin)
    pw = "Tt1-" + secrets.token_urlsafe(24)
    try:
        setup.apply_template(admin, 1, 0)
        setup.apply_retention(admin, 7)
        setup.apply_security(admin, INDEXER_ARN, READER_ARN)
        setup.apply_security(admin, INDEXER_ARN, READER_ARN)             # repeatable
        for name, arn in (("soc-test-indexer", INDEXER_ARN), ("soc-test-reader", READER_ARN)):
            admin.request("PUT", f"/_plugins/_security/api/internalusers/{name}", body={"password": pw, "backend_roles": [arn]})
        indexer_client, reader_client = _as("soc-test-indexer", pw), _as("soc-test-reader", pw)

        ix = Indexer(indexer_client, runtime.DeadLetters(factory, "indexer"), sleep=lambda s: None)
        ix.check_template()
        ix.handle(batch([line(vpn_fail(user=f"u{i}"), at=i) for i in range(12)]))       # creates the daily index
        assert ix.stats["indexed"] == 12 and ix.stats["rejected"] == 0, sql("SELECT error FROM pipeline_dead_letters")
        admin.request("POST", "/soc-events-*/_refresh")

        store = OpenSearchEventStore(reader_client)
        q = EventQuery(start=START, end=START + timedelta(hours=1), limit=5)
        page = store.search(q)
        assert len(page["items"]) == 5 and page["next_cursor"] and store.healthy() == (True, "ok")
        assert store.get(page["items"][0]["event_id"])["user"] == "u11"
        assert store.metrics(START + timedelta(hours=1))["events"] == 12

        def denied(client, method, path, **kw):
            with pytest.raises(OpenSearchError) as e:
                client.request(method, path, **kw)
            assert e.value.status == 403, (method, path, e.value.status)
        doc = b'{"index":{"_index":"soc-events-2027.01.15","_id":"X"}}\n{"event_id":"X"}\n'
        r = reader_client.request("POST", "/_bulk", body=doc, ndjson=True, ok=(200, 403))  # refused per item or per request
        assert r.get("status") == 403 or r["items"][0]["index"]["status"] == 403
        denied(reader_client, "DELETE", "/soc-events-2027.01.15")
        denied(reader_client, "PUT", f"/_index_template/{TEMPLATE_NAME}", body={"index_patterns": ["x-*"]})
        denied(reader_client, "POST", "/.opendistro_security/_search", body={})
        denied(indexer_client, "POST", "/soc-events-*/_search", body={"size": 1})
        denied(indexer_client, "DELETE", "/soc-events-2027.01.15")
        denied(indexer_client, "PUT", "/_plugins/_ism/policies/soc-test-other", body=retention_policy(1))
        denied(reader_client, "PUT", "/_plugins/_ism/policies/soc-test-other", body=retention_policy(1))
        r = indexer_client.request("POST", "/_bulk", ndjson=True, ok=(200, 403),
                                   body=b'{"index":{"_index":"other-index","_id":"X"}}\n{"a":1}\n')
        assert r.get("status") == 403 or r["items"][0]["index"]["status"] == 403          # only soc-events-*
        with pytest.raises(OpenSearchError) as e:
            _as("soc-test-reader", "wrong-password").request("GET", "/")
        assert e.value.status == 401
    finally:
        for name in ("soc-test-indexer", "soc-test-reader"):
            admin.request("DELETE", f"/_plugins/_security/api/internalusers/{name}", ok=(200, 404))
        for kind in ("rolesmapping", "roles"):
            for name in ("soc_indexer", "soc_reader"):
                admin.request("DELETE", f"/_plugins/_security/api/{kind}/{name}", ok=(200, 404))
        wipe(admin)
