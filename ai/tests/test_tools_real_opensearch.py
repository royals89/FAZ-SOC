"""The event tools against a REAL local OpenSearch node (scripts/dev/start-test-opensearch.sh plain),
with the production index template. Synthetic events. Skipped, and reported as NOT RUN, without
SOC_TEST_OPENSEARCH_URL. Not Amazon OpenSearch Service; no fine-grained access control here."""
import asyncio
import json
import os
import time
from datetime import timedelta

import pytest
from conftest import NOW, ScriptedModel, good_submission, iso

from soc_ai.agent import investigate
from soc_ai.schemas import InvestigationRequest
from soc_ai.tools import Scope, ToolBox

URL = os.environ.get("SOC_TEST_OPENSEARCH_URL")
pytestmark = pytest.mark.skipif(not URL, reason="SOC_TEST_OPENSEARCH_URL not set: real-OpenSearch tool tests NOT RUN")


@pytest.fixture
def real_store(world):
    from soc_backend.eventstore import OpenSearchEventStore
    from soc_backend.opensearch import OpenSearchClient
    from soc_workers.indexer import setup
    assert "localhost" in URL or "127.0.0.1" in URL, "refusing to run against a non-local OpenSearch"
    c = OpenSearchClient(URL, auth="none", allow_insecure=True, timeout=30)
    c.request("DELETE", "/soc-events-*", ok=(200, 404))
    setup.apply_template(c, 1, 0)
    lines = []
    for index, docs in world.fos.indices.items():                 # the same synthetic events as the stub tests
        for eid, doc in docs.items():
            lines += [json.dumps({"index": {"_index": index, "_id": eid}}), json.dumps(doc)]
    r = c.request("POST", "/_bulk", ndjson=True, body=("\n".join(lines) + "\n").encode(), params={"refresh": "true"})
    assert r["errors"] is False
    yield OpenSearchEventStore(c)
    c.request("DELETE", "/soc-events-*", ok=(200, 404))
    c.request("DELETE", "/_index_template/soc-events", ok=(200, 404))


def test_event_tools_return_real_search_results(world, real_store):
    box = ToolBox(scope=Scope(world.investigation_id, world.incident_id), data=world.data, events=real_store, now=lambda: NOW)
    r = box.call("search_security_events", {"start": iso(NOW - timedelta(hours=1)), "end": iso(NOW), "action": "ssl-login-fail", "limit": 50})
    assert r["ok"] and {e["event_id"] for e in r["data"]["events"]} == set(world.event_ids[:12])
    assert not box.call("search_security_events", {"start": iso(NOW - timedelta(hours=1)), "end": iso(NOW), "user": "user3"})["ok"]  # no such filter
    r = box.call("search_security_events", {"start": iso(NOW - timedelta(hours=1)), "end": iso(NOW), "limit": 5})
    assert r["ok"] and len(r["data"]["events"]) == 5 and r["data"]["next_cursor"]
    assert all(e["event_type"] != "traffic" for e in r["data"]["events"])           # security events only
    page2 = box.call("search_security_events", {"start": iso(NOW - timedelta(hours=1)), "end": iso(NOW), "limit": 5,
                                                "cursor": r["data"]["next_cursor"]})
    assert page2["ok"] and not {e["event_id"] for e in page2["data"]["events"]} & {e["event_id"] for e in r["data"]["events"]}
    dev = box.call("get_device_security_events", {"devid": "FGTESTSN00000001", "start": iso(NOW - timedelta(hours=1)), "end": iso(NOW), "limit": 50})
    assert dev["ok"] and len(dev["data"]["events"]) == 12
    # an injection-shaped search text is a literal, not a query
    lit = box.call("search_security_events", {"start": iso(NOW - timedelta(hours=1)), "end": iso(NOW), "text": "message:* OR _exists_:raw"})
    assert lit["ok"] and lit["data"]["events"] == []
    box.close()


def test_full_investigation_with_the_real_event_store(world, real_store):
    window = {"start": iso(NOW - timedelta(hours=1)), "end": iso(NOW), "action": "ssl-login-fail", "limit": 50}
    model = ScriptedModel([{"tools": [("get_incident_context", {}), ("search_security_events", window)]},
                           {"tools": [("submit_investigation", good_submission(world.event_ids))]}])
    res = asyncio.run(investigate(InvestigationRequest(investigation_id=world.investigation_id, incident_id=world.incident_id),
                      model=model, model_id="fake.scripted-model", data=world.data, events=real_store, now=lambda: NOW, timeout_seconds=60))
    assert res.status == "completed" and res.validation["unverified_event_ids"] == []
    assert set(res.supporting_event_ids) <= set(world.event_ids) and all(e.validated for e in res.evidence_references)
