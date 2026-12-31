"""database/roles.sql on real PostgreSQL: what the agent (soc_ai_reader) and the queue worker
(soc_ai) can and cannot do. NOT TESTED on Amazon RDS."""
import shutil
import subprocess

import pytest
from conftest import ROOT, URL, good_submission
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def roles(world):
    if not shutil.which("psql"):
        pytest.fail("psql is required to apply database/roles.sql in this test")
    u = make_url(URL)
    r = subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-v", f"db={u.database}", "-h", u.host, "-p", str(u.port),
                        "-U", u.username, "-d", u.database, "-f", str(ROOT / "database" / "roles.sql")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    engines = {n: create_engine(make_url(URL).set(username=n)) for n in ("soc_ai_reader", "soc_ai", "soc_worker")}
    yield engines
    for e in engines.values():
        e.dispose()


def denied(engine, statement):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with engine.begin() as c:
            c.execute(text(statement))


def test_agent_role_reads_its_tables_and_nothing_else(roles, world):
    from soc_ai.data import SocData
    from soc_ai.tools import Scope, ToolBox
    data = SocData(sessionmaker(bind=roles["soc_ai_reader"], expire_on_commit=False))
    box = ToolBox(scope=Scope(world.investigation_id, world.incident_id), data=data, events=world.events)
    for tool, args in (("get_incident_context", {}), ("get_incident_timeline", {}), ("get_related_incidents", {}),
                       ("get_firewall_details", {"devid": "FGTESTSN00000001"}),
                       ("get_detection_rule_details", {"rule_id": "FGT-VPN-001"})):
        assert box.call(tool, args)["ok"], tool                        # every database tool works with SELECT only
    box.close()
    r = roles["soc_ai_reader"]
    for stmt in ("UPDATE incidents SET status = 'closed'", "DELETE FROM incident_events", "INSERT INTO sites (code, name) VALUES ('X', 'x')",
                 "UPDATE firewalls SET name = 'x'", "UPDATE detection_rules SET enabled = false",
                 "INSERT INTO audit_events (actor_label, action, outcome) VALUES ('x', 'x', 'success')",
                 "UPDATE ai_investigations SET status = 'completed'", "INSERT INTO ai_tool_calls (investigation_id, sequence, tool_name, arguments, status) "
                 "VALUES (gen_random_uuid(), 1, 'x', '{}', 'ok')",
                 "SELECT * FROM users", "SELECT * FROM user_sessions", "SELECT * FROM audit_events", "SELECT * FROM ai_investigations",
                 "SELECT * FROM incident_notes", "SELECT * FROM system_configurations", "CREATE TABLE x (a int)"):
        denied(r, stmt)


def test_queue_worker_role_writes_only_ai_records_and_audit(roles, world):
    from soc_ai.schemas import InvestigationRequest, InvestigationResult
    from soc_ai.worker import Dispatcher, Worker
    inv = str(world.sql("INSERT INTO ai_investigations (incident_id, trigger) VALUES (:i, 'auto') RETURNING id", i=world.incident_id)[0][0])
    f = sessionmaker(bind=roles["soc_ai"], expire_on_commit=False)

    class Sqs:
        sent = []

        def send_message(self, **kw):
            self.sent.append(kw)
    from datetime import datetime, timedelta, timezone
    d = Dispatcher(f, Sqs(), "q", stale_after=timedelta(minutes=10))
    assert d.dispatch_once() == 1 and d.sweep() == 0
    w = Worker(f, None, "q", None)
    req = InvestigationRequest(investigation_id=inv, incident_id=world.incident_id)
    assert w._claim(req) == "claimed"
    w._store(req, InvestigationResult.model_validate({
        "investigation_id": inv, "incident_id": world.incident_id, "status": "completed", "model_id": "m", "prompt_version": "p",
        "investigated_at": datetime.now(timezone.utc), "submission": good_submission([]),
        "evidence_references": [{"event_id": world.event_ids[0], "claim": "c", "validated": True}],
        "tool_calls": [{"sequence": 1, "tool_name": "get_incident_context", "arguments": {}, "status": "ok", "duration_ms": 3, "result_summary": "found"}]}))
    assert world.sql("SELECT status FROM ai_investigations WHERE id = :i", i=inv)[0][0] == "completed"
    assert world.sql("SELECT count(*) FROM ai_tool_calls")[0][0] == 1 and world.sql("SELECT count(*) FROM audit_events")[0][0] == 1
    a = roles["soc_ai"]
    for stmt in ("UPDATE incidents SET severity = 'low'", "UPDATE incidents SET status = 'closed'", "DELETE FROM ai_investigations",
                 "UPDATE audit_events SET action = 'x'", "DELETE FROM audit_events", "SELECT * FROM users", "SELECT * FROM user_sessions",
                 "UPDATE firewalls SET name = 'x'", "UPDATE detection_rules SET enabled = false", "SELECT * FROM audit_events",
                 "INSERT INTO incidents (title, severity, source) VALUES ('x', 'low', 'manual')"):
        denied(a, stmt)


def test_detection_worker_role_can_queue_but_not_alter_investigations(roles, world):
    with roles["soc_worker"].begin() as c:
        c.execute(text("INSERT INTO ai_investigations (incident_id, trigger) VALUES (:i, 'auto')"), {"i": world.incident_id})
    denied(roles["soc_worker"], "UPDATE ai_investigations SET status = 'completed'")
    denied(roles["soc_worker"], "DELETE FROM ai_investigations")
