"""AI test fixtures.

Real: PostgreSQL (SOC_TEST_DATABASE_URL), the Strands Agents SDK loop, the bedrock-agentcore
application, pydantic validation. Emulated: SQS (moto). Hand-written stubs, labelled where they
are defined: OpenSearch (backend/tests/fake_opensearch.py), Athena, the AgentCore client.

FAKE MODEL: ScriptedModel replays tool calls written in the test. It is not a language model
and proves nothing about how a real model behaves. Log lines are SYNTHETIC (DEMO DATA).
"""
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in ("ai", "workers", "backend", "collector", "backend/tests", "workers/tests"):
    sys.path.insert(0, str(ROOT / p))
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from strands.models.model import Model  # noqa: E402

URL = os.environ.get("SOC_TEST_DATABASE_URL")
KEEP = {"roles", "permissions", "role_permissions", "alembic_version"}
NOW = datetime(2027, 1, 15, 12, 0, tzinfo=timezone.utc)        # "now" for the tools in tests
DEV = "FGTESTSN00000001"


@pytest.fixture(scope="session")
def db_engine():
    if not URL:
        pytest.fail("SOC_TEST_DATABASE_URL is not set (scripts/dev/start-test-postgres.sh). Tests are not skipped.")
    if "test" not in URL.rsplit("/", 1)[-1]:
        pytest.fail("Refusing to run: the test database name must contain 'test'.")
    from alembic import command
    from alembic.config import Config
    eng = create_engine(URL)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(ROOT / "database" / "alembic.ini"))
    with eng.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture
def factory(db_engine):
    yield sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    with db_engine.begin() as c:
        tables = [r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'")) if r[0] not in KEEP]
        c.execute(text("ALTER TABLE audit_events DISABLE TRIGGER USER"))
        c.execute(text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))
        c.execute(text("ALTER TABLE audit_events ENABLE TRIGGER USER"))
        c.execute(text("ALTER SEQUENCE incident_reference_seq RESTART"))


@pytest.fixture
def sql(db_engine):
    def run(statement, **params):
        with db_engine.begin() as c:
            res = c.execute(text(statement), params)
            return res.fetchall() if res.returns_rows else None
    return run


class ScriptedModel(Model):
    """FAKE MODEL. Each step is {"tools": [(name, input), ...]} or {"text": "..."} or a callable
    taking the conversation so far and returning such a dict (to react to tool results), or an
    Exception to raise."""

    def __init__(self, steps, usage=(1000, 200)):
        self.steps, self.calls, self.usage = list(steps), [], usage

    def get_config(self):
        return {"model_id": "fake.scripted-model"}

    def update_config(self, **kw):
        pass

    async def structured_output(self, output_model, prompt, system_prompt=None, **kw):
        raise NotImplementedError("the agent does not use forced structured output")
        yield {}

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kw):
        self.calls.append({"messages": json.loads(json.dumps(messages, default=str)),
                           "tools": [t["name"] for t in tool_specs or []], "system": system_prompt})
        step = self.steps.pop(0) if self.steps else {"text": "(script exhausted)"}
        if callable(step):
            step = step(self.calls[-1]["messages"])
        if isinstance(step, Exception):
            raise step
        if step.get("sleep"):
            import asyncio
            await asyncio.sleep(step["sleep"])
        yield {"messageStart": {"role": "assistant"}}
        if "text" in step:
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": step["text"]}}}
            yield {"contentBlockStop": {}}
        for i, (name, inp) in enumerate(step.get("tools", [])):
            yield {"contentBlockStart": {"start": {"toolUse": {"name": name, "toolUseId": f"t{len(self.calls)}-{i}"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(inp)}}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "tool_use" if step.get("tools") else "end_turn"}}
        yield {"metadata": {"usage": {"inputTokens": self.usage[0], "outputTokens": self.usage[1],
                                      "totalTokens": sum(self.usage)}, "metrics": {"latencyMs": 1}}}

    def tool_results(self, call_index=-1):
        """Tool results the model was shown before the given call, decoded."""
        out = []
        for m in self.calls[call_index]["messages"]:
            for block in m["content"]:
                if "toolResult" in block:
                    out.append(json.loads(block["toolResult"]["content"][0]["text"]))
        return out


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.fixture
def world(factory, sql):
    """One site, one firewall, one enforced detection rule, one incident with linked events, and a
    stub OpenSearch holding SYNTHETIC events around NOW."""
    from fake_opensearch import FakeOpenSearch
    from soc_backend.eventstore import OpenSearchEventStore
    from soc_backend.opensearch import OpenSearchClient
    from soc_workers.indexer.mapping import to_doc
    from soc_workers.normalize import to_event

    from soc_ai.data import SocData

    site = sql("INSERT INTO sites (code, name, country) VALUES ('MUM1', 'Mumbai DC', 'IN') RETURNING id")[0][0]
    fw = sql("INSERT INTO firewalls (devid, name, site_id) VALUES (:d, 'edge-fw-1', :s) RETURNING id", d=DEV, s=site)[0][0]
    rule = sql("INSERT INTO detection_rules (rule_key, name, category, severity, enabled) VALUES "
               "('FGT-VPN-001', 'SSL VPN brute force', 'vpn', 'high', true) RETURNING id")[0][0]
    ver = sql("INSERT INTO detection_rule_versions (rule_id, version, definition, definition_sha256) VALUES "
              "(:r, 1, CAST(:d AS jsonb), :h) RETURNING id", r=rule, h="0" * 64,
              d=json.dumps({"id": "FGT-VPN-001", "type": "threshold", "threshold": 10, "window": "5m"}))[0][0]
    inc = sql("INSERT INTO incidents (title, severity, category, source, correlation_key, firewall_id, site_id, "
              "first_event_at, last_event_at) VALUES ('SSL VPN brute force from 203.0.113.50', 'high', 'vpn', "
              "'detection', 'vpn:203.0.113.50', :f, :s, :a, :b) RETURNING id", f=fw, s=site,
              a=NOW - timedelta(minutes=30), b=NOW - timedelta(minutes=20))[0][0]
    sql("INSERT INTO detection_results (rule_version_id, incident_id, dedup_key, devid, matched_at, event_count, details) "
        "VALUES (:v, :i, 'k1', :d, :m, 12, CAST(:x AS jsonb))", v=ver, i=inc, d=DEV, m=NOW - timedelta(minutes=20),
        x=json.dumps({"correlation": {"src_ip": "203.0.113.50"}}))

    fos = FakeOpenSearch()
    store = OpenSearchEventStore(OpenSearchClient("https://opensearch.test", auth="none", transport=fos.transport))
    ids, n = [], [0]

    def add_event(raw: str, at: datetime, link: bool = False) -> str:
        n[0] += 1
        eid = f"01AJ{n[0]:022d}"
        ev = to_event({"v": 1, "event_id": eid, "recv_ts": iso(at), "faz_id": "faz-test", "peer_ip": "10.10.1.10", "raw": raw})
        doc = to_doc(ev, raw)
        doc["@timestamp"] = iso(at)
        fos.indices.setdefault("soc-events-" + at.strftime("%Y.%m.%d"), {})[eid] = doc
        if link:
            sql("INSERT INTO incident_events (incident_id, event_id, event_ts, devid, summary) VALUES (:i, :e, :t, :d, "
                "CAST(:s AS jsonb))", i=inc, e=eid, t=at, d=DEV, s=json.dumps({"action": doc.get("action"), "user": doc.get("user")}))
        ids.append(eid)
        return eid

    for k in range(12):
        add_event(f'logid="0101039426" type="event" subtype="vpn" devid="{DEV}" remip=203.0.113.50 user="user{k}" '
                  f'action="ssl-login-fail" reason="sslvpn_login_permission_denied" msg="SSL user failed to logged in"',
                  NOW - timedelta(minutes=30) + timedelta(seconds=30 * k), link=True)
    add_event(f'logid="0000000013" type="traffic" subtype="forward" devid="{DEV}" srcip=203.0.113.50 dstip=10.1.1.5 '
              f'dstport=443 action="deny"', NOW - timedelta(minutes=40))

    class World:
        pass
    w = World()
    w.incident_id, w.site_id, w.firewall_id, w.event_ids = str(inc), site, fw, ids
    w.fos, w.events, w.data, w.add_event, w.factory, w.sql = fos, store, SocData(factory), add_event, factory, sql
    w.investigation_id = str(uuid.uuid4())
    return w


def good_submission(event_ids, **over) -> dict:
    base = {
        "summary": "Twelve failed SSL VPN logins from 203.0.113.50 against edge-fw-1 in six minutes, each with a different user name.",
        "assessment": "suspicious", "suggested_severity": "medium", "confidence": "medium",
        "affected_sites": ["MUM1"], "affected_firewalls": [DEV],
        "timeline": [{"ts": iso(NOW - timedelta(minutes=30)), "description": "First failed login", "event_ids": event_ids[:1]}],
        "findings": [{"title": "Password spraying pattern", "detail": "One source, many user names, no success seen.",
                      "event_ids": event_ids[:3]}],
        "alternative_explanations": ["A misconfigured VPN client retrying with stale credentials"],
        "missing_evidence": ["Whether any login from this address succeeded before the 7-day window"],
        "recommended_actions": [{"action": "Check whether 203.0.113.50 is a known partner address",
                                 "rationale": "Rules out a benign source", "kind": "investigate"}],
    }
    return {**base, **over}
