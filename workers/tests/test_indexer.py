"""Indexer against the hand-written OpenSearch stub (backend/tests/fake_opensearch.py). NOT a real cluster."""
import json

import pytest

from fake_opensearch import FakeOpenSearch
from helpers import T0, deny, ips, line, vpn_fail
from soc_backend.opensearch import OpenSearchClient, OpenSearchError
from soc_workers import runtime
from soc_workers.indexer import setup
from soc_workers.indexer.mapping import (INDEX_PATTERN, PROPERTIES, index_name, index_template, retention_policy,
                                         to_doc)
from soc_workers.indexer.worker import Indexer, TemplateMissing
from soc_workers.normalize import decode_line, to_event
from soc_workers.stream import Batch


@pytest.fixture
def os_():
    return FakeOpenSearch()


def client(os_):
    return OpenSearchClient("http://stub:9200", auth="none", allow_insecure=True, transport=os_.transport)


def indexer(os_, factory, **kw):
    return Indexer(client(os_), runtime.DeadLetters(factory, "indexer"), sleep=lambda s: None, **kw)


def batch(lines):
    return Batch("shardId-0", [(str(100 + i), ln) for i, ln in enumerate(lines)], str(100 + len(lines)), None, None)


# --- mapping -----------------------------------------------------------------------------------------
def test_template_indexes_selected_fields_only():
    t = index_template(shards=2, replicas=1)
    m = t["template"]["mappings"]
    assert t["index_patterns"] == ["soc-events-*"] and m["dynamic"] is False
    assert m["properties"]["extra"] == {"type": "object", "enabled": False}
    assert m["properties"]["raw"] == {"type": "keyword", "index": False, "doc_values": False}
    assert m["properties"]["src_ip"]["type"] == "ip" and m["properties"]["message"]["type"] == "text"
    assert t["template"]["settings"]["index"]["number_of_shards"] == 2
    assert len(PROPERTIES) < 45                                      # a deliberate, bounded field list


def test_retention_policy_deletes_after_seven_days():
    p = retention_policy()["policy"]
    hot, delete = p["states"]
    assert hot["transitions"] == [{"state_name": "delete", "conditions": {"min_index_age": "7d"}}]
    assert delete["actions"] == [{"delete": {}}] and p["ism_template"][0]["index_patterns"] == [INDEX_PATTERN]


def test_document_shape_and_daily_index_name():
    env = decode_line(line(ips() + ' srcport=4444 dstport=80 proto=6 msg="applications3: Test.Signature.Name" customfield="x"', at=30))
    ev = to_event(env)
    doc = to_doc(ev, env["raw"])
    assert doc["@timestamp"] == "2027-01-15T08:00:30.000Z" and index_name(ev["ts"]) == "soc-events-2027.01.15"
    assert doc["event_id"] == env["event_id"] and doc["src_ip"] == "203.0.113.77" and doc["dst_port"] == 80
    assert doc["threat"]["attack"] == "Test.Signature.Name" and doc["message_id"] == 16384
    assert doc["extra"] == {"customfield": "x"} and doc["raw"] == env["raw"]
    assert "ts" not in doc and "peer_ip" not in doc and "timestamp" not in doc
    unknown = set(doc) - set(PROPERTIES)
    assert unknown == set()                                          # nothing outside the mapping is sent
    assert "raw" not in to_doc(ev, None)
    assert index_name(T0 + 16 * 3600 - 1) == "soc-events-2027.01.15" and index_name(T0 + 16 * 3600) == "soc-events-2027.01.16"


# --- setup ---------------------------------------------------------------------------------------------
def test_setup_applies_template_policy_and_roles_and_is_repeatable(os_):
    c = client(os_)
    setup.apply_template(c, 3, 1)
    assert setup.apply_retention(c, 7) == "created" and setup.apply_retention(c, 7) == "updated"
    setup.apply_security(c, "arn:aws:iam::111122223333:role/soc-prod-opensearch-indexer",
                         "arn:aws:iam::111122223333:role/soc-prod-backend")
    assert os_.templates["soc-events"]["template"]["mappings"]["dynamic"] is False
    assert os_.policies["soc-events-retention"]["policy"]["states"][0]["transitions"][0]["conditions"] == {"min_index_age": "7d"}
    assert os_.roles["soc_reader"]["index_permissions"] == [{"index_patterns": ["soc-events-*"], "allowed_actions": ["read"]}]
    assert "read" not in os_.roles["soc_indexer"]["index_permissions"][0]["allowed_actions"]
    assert os_.mappings["soc_reader"] == {"backend_roles": ["arn:aws:iam::111122223333:role/soc-prod-backend"]}
    setup.apply_security(c, "arn:aws:iam::111122223333:role/soc-prod-opensearch-indexer",
                         "arn:aws:iam::111122223333:role/soc-prod-backend, arn:aws:iam::111122223333:role/soc-prod-ai-agent")
    assert os_.mappings["soc_reader"] == {"backend_roles": ["arn:aws:iam::111122223333:role/soc-prod-backend",
                                                            "arn:aws:iam::111122223333:role/soc-prod-ai-agent"]}
    assert os_.mappings["soc_indexer"] == {"backend_roles": ["arn:aws:iam::111122223333:role/soc-prod-opensearch-indexer"]}


def test_indexer_refuses_to_start_without_the_template(os_, factory):
    ix = indexer(os_, factory)
    with pytest.raises(TemplateMissing):
        ix.check_template()
    setup.apply_template(client(os_), 3, 1)
    ix.check_template()


# --- indexing ------------------------------------------------------------------------------------------
def test_events_are_indexed_by_event_id_and_replays_do_not_duplicate(os_, factory):
    lines = [line(vpn_fail(user=f"u{i}"), at=i) for i in range(50)]
    ix = indexer(os_, factory)
    ix.handle(batch(lines))
    assert len(os_.docs()) == 50 and ix.stats["indexed"] == 50 and os_.bulk_calls == 1
    ix.handle(batch(lines))                                           # replay after a crash before the checkpoint
    assert len(os_.docs()) == 50 and ix.stats["indexed"] == 100
    ids = {json.loads(ln)["event_id"] for ln in lines}
    assert set(os_.indices["soc-events-2027.01.15"]) == ids


def test_large_batches_are_split_into_bounded_bulk_requests(os_, factory):
    ix = indexer(os_, factory, max_bulk_docs=20)
    ix.handle(batch([line(deny(port=i), at=i) for i in range(95)]))
    assert os_.bulk_calls == 5 and len(os_.docs()) == 95
    ix = indexer(os_, factory, max_bulk_bytes=2000)
    ix.handle(batch([line(deny(port=i + 500), at=i) for i in range(20)]))
    assert os_.bulk_calls > 8 and len(os_.docs()) == 115


def test_overloaded_items_are_retried_and_then_succeed(os_, factory):
    lines = [line(vpn_fail(user=f"u{i}"), at=i) for i in range(10)]
    eid = json.loads(lines[3])["event_id"]
    os_.item_status[eid] = [429, 503]
    ix = indexer(os_, factory)
    ix.handle(batch(lines))
    assert len(os_.docs()) == 10 and ix.stats["item_retries"] == 2 and os_.bulk_calls == 3 and ix.dead.total == 0


def test_persistent_overload_fails_the_batch_so_it_is_read_again(os_, factory, sql):
    lines = [line(vpn_fail(), at=i) for i in range(4)]
    os_.item_status[json.loads(lines[0])["event_id"]] = [429] * 10
    ix = indexer(os_, factory, item_retries=2)
    with pytest.raises(OpenSearchError) as e:
        ix.handle(batch(lines))
    assert e.value.retryable and sql("SELECT count(*) FROM pipeline_dead_letters")[0][0] == 0      # not dead-lettered
    os_.item_status.clear()
    ix.handle(batch(lines))
    assert len(os_.docs()) == 4


@pytest.mark.parametrize("status", [503, 429, 0])
def test_cluster_errors_raise_and_nothing_is_dropped(os_, factory, status):
    os_.fail_requests = [status]
    ix = indexer(os_, factory)
    with pytest.raises(OpenSearchError) as e:
        ix.handle(batch([line(vpn_fail())]))
    assert e.value.retryable and ix.dead.total == 0


def test_rejected_documents_and_bad_envelopes_go_to_dead_letters_with_a_reference_only(os_, factory, sql):
    lines = [line(vpn_fail(user=f"u{i}"), at=i) for i in range(5)] + [b"this is not an envelope"]
    eid = json.loads(lines[2])["event_id"]
    os_.item_status[eid] = [400]
    ix = indexer(os_, factory)
    ix.handle(batch(lines))
    assert len(os_.docs()) == 4 and ix.stats["rejected"] == 1 and ix.stats["bad_envelopes"] == 1
    rows = sql("SELECT consumer, shard_id, sequence_number, event_id, reason, error FROM pipeline_dead_letters ORDER BY id")
    assert [(r[4], r[3]) for r in rows] == [("bad_envelope", None), ("index_rejected", eid)]
    assert rows[1][2] == "102" and "mapper_parsing_exception" in rows[1][5] and rows[0][0] == "indexer"
    assert "sslvpn_login_permission_denied" not in str(rows)           # no log content in the table


def test_dead_letter_rows_are_capped_but_everything_is_counted(factory, sql):
    dl = runtime.DeadLetters(factory, "indexer")
    dl.write([{"reason": "bad_envelope", "error": "x" * 5000} for _ in range(250)])
    assert dl.total == 250 and sql("SELECT count(*), max(length(error)) FROM pipeline_dead_letters")[0] == (100, 1024)


def test_raw_message_can_be_left_out_of_the_index(os_, factory):
    ix = indexer(os_, factory, store_raw=False)
    ix.handle(batch([line(vpn_fail())]))
    assert "raw" not in os_.docs()[0] and os_.docs()[0]["user"] == "jdoe"


# --- client ---------------------------------------------------------------------------------------------
def test_client_requires_https_and_signs_requests_for_the_es_service(os_):
    import botocore.session
    import httpx
    with pytest.raises(ValueError, match="https"):
        OpenSearchClient("http://search.internal", auth="none")
    with pytest.raises(ValueError, match="region"):
        OpenSearchClient("https://search.internal")
    with pytest.raises(ValueError):
        OpenSearchClient("https://search.internal/path", auth="none")
    seen = {}

    def handler(request):
        seen.update(request.headers)
        return httpx.Response(200, json={})
    import boto3
    c = OpenSearchClient("https://vpc-soc.ap-south-1.es.amazonaws.com", region="ap-south-1",
                         transport=httpx.MockTransport(handler),
                         aws_session=boto3.Session(aws_access_key_id="AKIDEXAMPLE", aws_secret_access_key="secret",
                                                   aws_session_token="token"))
    c.request("POST", "/_bulk", body=b'{"index":{}}\n{}\n', ndjson=True)
    assert "Credential=AKIDEXAMPLE/" in seen["authorization"] and "/ap-south-1/es/aws4_request" in seen["authorization"]
    assert seen["x-amz-security-token"] == "token" and "secret" not in str(seen)
