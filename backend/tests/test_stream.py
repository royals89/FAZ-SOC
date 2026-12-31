"""Live incident stream, exercised over a real HTTP connection to a real uvicorn server."""
import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from conftest import BASE
from test_authz import new_incident


@pytest.fixture
def server(env):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(env.app, log_level="warning", lifespan="off"))
    t = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    deadline = time.time() + 10
    while not srv.started and time.time() < deadline:
        time.sleep(0.02)
    assert srv.started
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(timeout=10)


def cookie(user):
    return {"Cookie": "__Host-soc_session=" + user.c.cookies.get("__Host-soc_session")}


def read_events(lines, want, timeout=10):
    """`lines` is one iterator per response (resp.iter_lines()), reused across calls."""
    out, cur, deadline = [], {}, time.time() + timeout
    for line in lines:
        if line == "":
            if cur:
                out.append(cur)
                cur = {}
            if len(out) >= want:
                return out
        elif not line.startswith(":") and ":" in line:
            k, v = line.split(":", 1)
            cur[k] = v.strip()
        assert time.time() < deadline, f"timed out with {out}"
    return out


def test_stream_delivers_new_and_changed_incidents(env, users, server):
    with httpx.Client(timeout=10) as c, c.stream("GET", server + "/api/v1/stream", headers=cookie(users.analyst)) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["cache-control"] == "no-store"
        lines = r.iter_lines()
        inc = new_incident(users.lead, title="Synthetic stream incident")
        ev = [e for e in read_events(lines, 2) if e.get("event") == "incident"][0]
        data = json.loads(ev["data"])
        assert data["id"] == inc["id"] and data["reference"] == "INC-000001" and data["status"] == "new"
        assert ev["id"] == data["updated_at"]
        users.lead.patch(f"/incidents/{inc['id']}", {"version": 1, "status": "triaged"})
        nxt = json.loads(read_events(lines, 1)[0]["data"])
        assert (nxt["status"], nxt["version"]) == ("triaged", 2)
        assert env.app.state.stream_clients == 1
    deadline = time.time() + 5
    while env.app.state.stream_clients and time.time() < deadline:
        time.sleep(0.05)
    assert env.app.state.stream_clients == 0                      # slot released after disconnect


def test_stream_resumes_from_last_event_id(env, users, server):
    inc = new_incident(users.lead)
    stamp = users.lead.get(f"/incidents/{inc['id']}").json()["updated_at"]
    before = env.sql("SELECT (updated_at - interval '1 second')::text FROM incidents")[0][0].replace(" ", "T")
    with httpx.Client(timeout=10) as c:
        with c.stream("GET", server + "/api/v1/stream", headers={**cookie(users.analyst), "Last-Event-ID": before}) as r:
            assert json.loads(read_events(r.iter_lines(), 2)[-1]["data"])["id"] == inc["id"]          # missed update is replayed
        with c.stream("GET", server + "/api/v1/stream", headers={**cookie(users.analyst), "Last-Event-ID": "garbage"}) as r:
            assert r.status_code == 200


def test_stream_requires_a_session_and_permission_and_has_a_client_cap(env, users, server):
    with httpx.Client(timeout=10) as c:
        assert c.get(server + "/api/v1/stream").status_code == 401
        assert c.get(server + "/api/v1/stream", headers=cookie(users.nobody)).status_code == 403
        env.app.state.stream_clients = env.settings.max_stream_clients
        try:
            r = c.get(server + "/api/v1/stream", headers=cookie(users.analyst))
            assert r.status_code == 503 and r.json()["error"]["code"] == "stream_capacity" and r.headers["retry-after"] == "30"
        finally:
            env.app.state.stream_clients = 0


def test_stream_ends_when_the_session_reaches_its_absolute_limit(env, users, server):
    env.sql("UPDATE user_sessions SET absolute_expires_at = now() + interval '1 second' WHERE user_id = :u",
            u=users.analyst.id)
    with httpx.Client(timeout=10) as c, c.stream("GET", server + "/api/v1/stream", headers=cookie(users.analyst)) as r:
        events = read_events(r.iter_lines(), 2, timeout=8)
        assert events[-1]["event"] == "session_expired"


def test_stream_accepts_a_last_event_id_without_a_time_zone(env, users, server):
    new_incident(users.lead)
    with httpx.Client(timeout=10) as c:
        for value in ("2026-01-01T00:00:00", "9999-12-31T23:59:59", "0001-01-01T00:00:00"):
            with c.stream("GET", server + "/api/v1/stream", headers={**cookie(users.analyst), "Last-Event-ID": value}) as r:
                assert r.status_code == 200, value


@pytest.mark.parametrize("how", ["logout", "user_disabled", "role_removed"])
def test_stream_ends_when_the_session_or_permission_is_withdrawn(env, users, server, how):
    """An open stream re-checks its session; it must not keep delivering after access is withdrawn."""
    with httpx.Client(timeout=10) as c, c.stream("GET", server + "/api/v1/stream", headers=cookie(users.analyst)) as r:
        assert r.status_code == 200
        lines = r.iter_lines()
        if how == "logout":
            env.sql("UPDATE user_sessions SET revoked_at = now() WHERE user_id = :u", u=users.analyst.id)
        elif how == "user_disabled":
            env.sql("UPDATE users SET is_active = false WHERE id = :u", u=users.analyst.id)
        else:
            env.sql("DELETE FROM user_role_assignments WHERE user_id = :u", u=users.analyst.id)
        events = read_events(lines, 2, timeout=8)               # the retry hint, then the end-of-session event
        assert events[-1]["event"] == "session_expired"
        new_incident(users.lead, title="Synthetic incident after access was withdrawn")
        assert [ln for ln in lines if "Synthetic incident after" in ln] == []     # stream closed; nothing more is delivered
