"""Start the real worker entry points (main()) in this process against emulated AWS (moto), real PostgreSQL
and an HTTP wrapper around the OpenSearch stub. Synthetic events only."""
import json
import os
import signal
import socket
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
import httpx
import pytest
from moto import mock_aws

from conftest import RULES_DIR
from fake_opensearch import FakeOpenSearch
from helpers import ips, line, vpn_fail

STREAM = "soc-entry-stream"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as r:
        return json.loads(r.read())


def run_main(main, port, until, timeout=30.0):
    """Run main() here (signal handlers need the main thread); a helper thread waits for `until`, then sends SIGTERM."""
    seen = {}

    def watch():
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                seen["metrics"] = get(port, "/metrics")
                seen["health"] = get(port, "/healthz")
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
def aws_env(db_engine, factory, monkeypatch):
    with mock_aws():
        k = boto3.client("kinesis", region_name="ap-south-1")
        k.create_stream(StreamName=STREAM, ShardCount=1)
        port = free_port()
        for key, value in {"AWS_REGION": "ap-south-1", "SOC_KINESIS_STREAM": STREAM, "SOC_HEALTH_PORT": str(port),
                           "SOC_DATABASE_URL": db_engine.url.render_as_string(hide_password=False),
                           "SOC_RULES_DIR": str(RULES_DIR), "SOC_LOG_LEVEL": "WARNING"}.items():
            monkeypatch.setenv(key, value)
        for key in ("SOC_AWS_CREDENTIALS_FILE", "SOC_ALERT_TOPIC_ARN", "SOC_DETECTION_MODE", "SOC_CLOUDWATCH_NAMESPACE"):
            monkeypatch.delenv(key, raising=False)
        yield k, port


def test_detection_worker_process_end_to_end(aws_env, sql, monkeypatch):
    from soc_workers.detection import worker
    k, port = aws_env
    sns = boto3.client("sns", region_name="ap-south-1")
    topic = sns.create_topic(Name="alerts")["TopicArn"]
    monkeypatch.setenv("SOC_DETECTION_MODE", "enforce")
    monkeypatch.setenv("SOC_ALERT_TOPIC_ARN", topic)
    monkeypatch.setenv("SOC_CLOUDWATCH_NAMESPACE", "SOC/Detection")
    monkeypatch.setattr(worker, "_background", lambda stop, d, interval=0.2: _fast_background(stop, d))
    k.put_record(StreamName=STREAM, Data=b"\n".join([line(ips())] + [line(vpn_fail(), at=i) for i in range(10)]) + b"\n",
                 PartitionKey="a")
    seen = run_main(worker.main, port, lambda m: m.get("alerts_sent", 0) >= 1 and m.get("incidents_created", 0) >= 2)
    assert seen.get("ok"), seen
    assert seen["health"] == {"status": "ok"} and seen["metrics"]["mode"] == "enforce" and seen["metrics"]["events"] == 11
    assert sorted(sql("SELECT category, severity FROM incidents")) == [("ips", "high"), ("vpn_authentication", "medium")]
    assert sql("SELECT status FROM notification_records") == [("sent",)]
    assert sql("SELECT count(*) FROM stream_checkpoints WHERE consumer = 'detection'")[0][0] == 1
    # the single-instance lock is released on shutdown
    assert sql("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")[0][0] == 0


def _fast_background(stop, dispatcher):
    while not stop.wait(0.2):
        dispatcher.dispatch_once()


def test_detection_worker_defaults_to_observe_mode(aws_env, sql):
    from soc_workers.detection import worker
    k, port = aws_env
    k.put_record(StreamName=STREAM, Data=line(ips()) + b"\n", PartitionKey="a")
    seen = run_main(worker.main, port, lambda m: m.get("results", 0) >= 1)
    assert seen.get("ok") and seen["metrics"]["mode"] == "observe"
    assert sql("SELECT (SELECT count(*) FROM detection_results), (SELECT count(*) FROM incidents)")[0] == (1, 0)


def test_detection_worker_refuses_to_start_with_a_broken_rule(aws_env, tmp_path, monkeypatch):
    from soc_workers.detection import worker
    from soc_workers.detection.conditions import RuleError
    (tmp_path / "bad.yaml").write_text("id: broken\n")
    monkeypatch.setenv("SOC_RULES_DIR", str(tmp_path))
    with pytest.raises(RuleError):
        worker.main()


def test_workers_name_the_missing_setting(monkeypatch):
    from soc_workers.indexer import worker
    for key in ("SOC_KINESIS_STREAM", "AWS_REGION", "SOC_OPENSEARCH_ENDPOINT"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(SystemExit, match="SOC_KINESIS_STREAM"):
        worker.main()


@pytest.fixture
def opensearch_http():
    """The OpenSearch stub behind a real local HTTP listener."""
    fake = FakeOpenSearch()

    class H(BaseHTTPRequestHandler):
        def _do(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            resp = fake._handle(httpx.Request(self.command, f"http://stub{self.path}", content=body, headers=dict(self.headers)))
            self.send_response(resp.status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp.content)))
            self.end_headers()
            self.wfile.write(resp.content)
        do_GET = do_POST = do_PUT = _do

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield fake, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_indexer_process_end_to_end(aws_env, opensearch_http, sql, monkeypatch, capsys):
    from soc_workers.indexer import setup, worker
    k, port = aws_env
    fake, url = opensearch_http
    monkeypatch.setenv("SOC_OPENSEARCH_ENDPOINT", url)
    monkeypatch.setenv("SOC_OPENSEARCH_AUTH", "none")
    with pytest.raises(worker.TemplateMissing):
        worker.main()                                                   # set-up has not been run yet
    assert setup.main([]) == 0 and "soc-events" in fake.templates and "retention policy" in capsys.readouterr().out
    lines = [line(vpn_fail(user=f"u{i}"), at=i) for i in range(40)]
    k.put_record(StreamName=STREAM, Data=b"\n".join(lines) + b"\n", PartitionKey="a")
    seen = run_main(worker.main, port, lambda m: m.get("indexed", 0) >= 40)
    assert seen.get("ok"), seen
    assert len(fake.docs()) == 40 and fake.docs()[0]["event_type"] == "event"
    assert sql("SELECT count(*) FROM stream_checkpoints WHERE consumer = 'indexer'")[0][0] == 1
