"""The real worker entry point (python -m soc_ai.worker) against the real AgentCore application
served over HTTP by uvicorn on a local port, emulated SQS (moto) and real PostgreSQL.
FAKE MODEL (conftest.ScriptedModel). This is the local form of the AgentCore Runtime contract
(POST /invocations, GET /ping); it is not Amazon Bedrock AgentCore."""
import json
import os
import signal
import socket
import threading
import time
import urllib.request

import boto3
import pytest
import uvicorn
from conftest import ScriptedModel, good_submission
from moto import mock_aws

from soc_ai import runtime_app, worker
from soc_ai.agent import AgentSettings
from soc_ai.tools import ToolLimits


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as r:
        return json.loads(r.read())


def run_main(main, port, until, timeout=30.0):
    seen = {}

    def watch():
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                seen["metrics"], seen["health"] = get(port, "/metrics"), get(port, "/healthz")
                if until(seen["metrics"]):
                    seen["ok"] = True
                    break
            except OSError:
                pass
            time.sleep(0.2)
        os.kill(os.getpid(), signal.SIGTERM)
    old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        main()
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    t.join(5)
    return seen


@pytest.fixture
def agent_server(world, monkeypatch):
    deps = {"settings": AgentSettings(model_id="fake.scripted-model", region="ap-south-1", timeout_seconds=30),
            "events": world.events, "archive": None, "limits": ToolLimits(), "data": world.data}

    def dependencies():
        return {**deps, "model": ScriptedModel([{"tools": [("get_incident_context", {}), ("get_incident_timeline", {})]},
                                                {"tools": [("submit_investigation", good_submission(world.event_ids))]}])}
    monkeypatch.setattr(runtime_app, "dependencies", dependencies)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(runtime_app.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        try:
            assert get(port, "/ping")["status"]
            break
        except OSError:
            time.sleep(0.05)
    yield port
    server.should_exit = True
    t.join(5)


def test_worker_main_processes_a_queued_investigation_over_http_and_stops_on_sigterm(world, agent_server, db_engine, monkeypatch):
    with mock_aws():
        sqs = boto3.client("sqs", region_name="ap-south-1")
        q = sqs.create_queue(QueueName="soc-ai-entry")["QueueUrl"]
        port = free_port()
        for k, v in {"AWS_REGION": "ap-south-1", "SOC_AI_QUEUE_URL": q, "SOC_HEALTH_PORT": str(port),
                     "SOC_DATABASE_URL": db_engine.url.render_as_string(hide_password=False), "SOC_LOG_LEVEL": "WARNING",
                     "SOC_AI_RUNTIME_URL": f"http://127.0.0.1:{agent_server}", "SOC_AI_POLL_WAIT_SECONDS": "1",
                     "SOC_AI_INVOKE_TIMEOUT_SECONDS": "30", "SOC_AI_PRICE_INPUT_PER_MTOK": "2.2",
                     "SOC_AI_PRICE_OUTPUT_PER_MTOK": "11"}.items():
            monkeypatch.setenv(k, v)
        for k in ("SOC_AWS_CREDENTIALS_FILE", "SOC_CLOUDWATCH_NAMESPACE", "SOC_AI_RUNTIME_ARN", "AWS_ENDPOINT_URL_SQS"):
            monkeypatch.delenv(k, raising=False)
        inv = world.sql("INSERT INTO ai_investigations (incident_id, trigger) VALUES (:i, 'auto') RETURNING id", i=world.incident_id)[0][0]
        seen = run_main(worker.main, port, lambda m: m.get("ai_completed", 0) >= 1)
        assert seen.get("ok"), seen
        assert seen["health"] == {"status": "ok"} and seen["metrics"]["ai_enqueued"] == 1 and seen["metrics"]["ai_queue_backlog"] == 0
        row = world.sql("SELECT status, enqueued_at IS NOT NULL, estimated_cost_usd, summary FROM ai_investigations WHERE id = :i", i=inv)[0]
        assert row[0] == "completed" and row[1] is True and float(row[2]) == 0.0088 and row[3]
        assert world.sql("SELECT count(*) FROM ai_tool_calls WHERE investigation_id = :i", i=inv)[0][0] == 3


def test_worker_main_refuses_to_start_without_required_settings(monkeypatch):
    for k in ("AWS_REGION", "SOC_AI_QUEUE_URL", "SOC_AI_RUNTIME_ARN", "SOC_AI_RUNTIME_URL"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit, match="AWS_REGION is required"):
        worker.main()
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.setenv("SOC_AI_QUEUE_URL", "https://sqs.ap-south-1.amazonaws.com/123456789012/q")
    monkeypatch.setenv("SOC_AI_INVOKE_TIMEOUT_SECONDS", "5000")
    with pytest.raises(SystemExit, match="between 30 and 840"):
        worker.main()
    monkeypatch.setenv("SOC_AI_INVOKE_TIMEOUT_SECONDS", "300")
    with pytest.raises(SystemExit, match="SOC_AI_RUNTIME_ARN is required"):
        worker.main()
