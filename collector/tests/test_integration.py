"""Socket -> receiver -> spool -> publisher -> Kinesis (in-memory fake and moto)."""
import asyncio
import hashlib
import json
import shutil
import ssl
import subprocess
import urllib.request

import pytest

from fixtures import synthetic_fortigate as fx
from helpers import FakeKinesis, pub_cfg, run, rx_cfg, spool_cfg
from soc_collector import envelope
from soc_collector.publisher import Publisher
from soc_collector.receiver import Receiver
from soc_collector.spool import list_segments


async def send(port, data: bytes, ssl_ctx=None, chunk=65536):
    r, w = await asyncio.open_connection("127.0.0.1", port, ssl=ssl_ctx)
    for i in range(0, len(data), chunk):
        w.write(data[i:i + chunk])
        await w.drain()
    w.close()
    await w.wait_closed()


async def wait_for(cond, timeout=20.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.02)


def publish_all(tmp, client=None, **kw):
    k = client or FakeKinesis()
    pub = Publisher(pub_cfg(tmp, **kw), k, sleep=lambda s: None)
    while pub.run_once():
        pass
    pub.reader.close()
    return k, pub


def test_lf_and_octet_streams_arrive_complete_and_unmodified(tmp_path):
    lines = [l.encode() for l in fx.generate(6000, pad_to=600)] + [l.encode() for l in fx.ALL]
    lf = b"".join(l + b"\n" for l in lines[:3000])
    octet = b"".join(b"%d %s" % (len(l), l) for l in lines[3000:])

    async def go():
        rx = Receiver(rx_cfg(tmp_path))
        await rx.start()
        await asyncio.gather(send(rx.port, lf, chunk=1000), send(rx.port, octet, chunk=777))
        await wait_for(lambda: rx.events == len(lines))
        m = rx.metrics()
        await rx.stop()
        return m
    m = run(go())
    assert m["received_events_total"] == len(lines) and m["faz_sources"]["faz-test"]["events"] == len(lines)
    assert m["received_bytes_total"] == sum(len(l) for l in lines)
    k, pub = publish_all(tmp_path)
    envs = k.envelopes()
    assert sorted(envelope.raw_bytes(e) for e in envs) == sorted(lines)
    assert len({e["event_id"] for e in envs}) == len(lines)
    for e in envs:
        raw = envelope.raw_bytes(e)
        assert e["raw_sha256"] == hashlib.sha256(raw).hexdigest()
        assert e["faz_id"] == "faz-test" and e["peer_ip"] == "127.0.0.1"
        assert e["_partition_key"] == e.get("devid", "faz-test")
    assert pub.m["published_events_total"] == len(lines)


def test_unregistered_source_is_rejected_and_nothing_is_stored(tmp_path):
    async def go():
        rx = Receiver(rx_cfg(tmp_path, sources='{"faz-a": ["10.99.99.99/32"]}'))
        await rx.start()
        try:
            await send(rx.port, b"devid=EVIL a=1\n" * 100)
        except (ConnectionError, OSError):
            pass
        await wait_for(lambda: rx.rejected_connections == 1)
        ev = rx.events
        await rx.stop()
        return ev
    assert run(go()) == 0
    k, _ = publish_all(tmp_path)
    assert k.accepted == []


def test_plaintext_must_be_enabled_explicitly(tmp_path):
    async def go():
        rx = Receiver(rx_cfg(tmp_path, allow_plaintext=False))
        with pytest.raises(SystemExit):
            await rx.start()
        await rx.spool.close()
    run(go())


def test_binary_and_malformed_input_is_preserved(tmp_path):
    msgs = [b"\xff\xfe\x00\x01 not text at all", b"plain garbage without keys", b'devid="FG1" msg="ok"',
            b"devid=FG1 trailing-cr\r", b"=== === ===", bytes(range(1, 10)) + bytes(range(11, 256))]
    stream = b"".join(b"%d %s" % (len(m), m) for m in msgs)

    async def go():
        rx = Receiver(rx_cfg(tmp_path))
        await rx.start()
        await send(rx.port, stream)
        await wait_for(lambda: rx.events == len(msgs))
        no_devid = rx.no_devid
        await rx.stop()
        return no_devid
    assert run(go()) == 4
    k, _ = publish_all(tmp_path)
    assert sorted(k.raws()) == sorted(msgs)


def test_oversize_message_goes_to_deadletter_verbatim(tmp_path):
    big = b"devid=FG1 msg=" + b"Z" * 5000

    async def go():
        rx = Receiver(rx_cfg(tmp_path, max_message_bytes=1024))
        await rx.start()
        await send(rx.port, b"devid=FG1 a=1\n" + big + b"\ndevid=FG1 a=2\n", chunk=300)
        await wait_for(lambda: rx.events == 2 and rx.oversize_messages == 1)
        await rx.stop()
    run(go())
    files = list((tmp_path / "deadletter").glob("oversize-*.bin"))
    assert len(files) == 1 and files[0].read_bytes() == big
    meta = json.loads((tmp_path / "deadletter" / (files[0].name + ".json")).read_text())
    assert meta["faz_id"] == "faz-test"
    k, _ = publish_all(tmp_path)
    assert sorted(k.raws()) == [b"devid=FG1 a=1", b"devid=FG1 a=2"]


def test_unterminated_final_message_is_kept_and_flagged(tmp_path):
    async def go():
        rx = Receiver(rx_cfg(tmp_path))
        await rx.start()
        await send(rx.port, b"devid=FG1 a=1\ndevid=FG1 cut-off-here")
        await wait_for(lambda: rx.events == 2)
        await rx.stop()
    run(go())
    k, _ = publish_all(tmp_path)
    envs = {envelope.raw_bytes(e): e for e in k.envelopes()}
    assert envs[b"devid=FG1 cut-off-here"]["truncated"] is True
    assert "truncated" not in envs[b"devid=FG1 a=1"]


def test_health_and_metrics_endpoints(tmp_path):
    async def go():
        rx = Receiver(rx_cfg(tmp_path))
        await rx.start()
        await send(rx.port, b"".join(l.encode() + b"\n" for l in fx.generate(500)))
        await wait_for(lambda: rx.events == 500)
        loop = asyncio.get_running_loop()

        def get(path):
            with urllib.request.urlopen(f"http://127.0.0.1:{rx.health_port}{path}", timeout=5) as r:
                return r.status, json.loads(r.read())
        h = await loop.run_in_executor(None, get, "/healthz")
        m = await loop.run_in_executor(None, get, "/metrics")
        await rx.stop()
        return h, m
    (hs, h), (ms, m) = run(go())
    assert hs == 200 and h["status"] == "ok" and h["spool_level"] == "ok"
    for f in ("uptime_seconds", "received_events_total", "received_events_per_sec", "received_bytes_per_sec",
              "last_event_received_ts", "faz_sources", "spool", "rejected_connections_total"):
        assert f in m
    assert m["faz_sources"]["faz-test"]["last_event_ts"] is not None
    for f in ("pending_bytes", "free_bytes", "utilization", "level", "blocked"):
        assert f in m["spool"]


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    if not shutil.which("openssl"):
        pytest.skip("openssl CLI not available")
    d = tmp_path_factory.mktemp("pki")

    def sh(*a):
        subprocess.run(a, cwd=d, check=True, capture_output=True)
    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt",
       "-subj", "/CN=TEST CA (throwaway)", "-days", "2",
       "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    (d / "ext.cnf").write_text("subjectAltName=IP:127.0.0.1,DNS:localhost\n")
    for name in ("server", "client"):
        sh("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{name}.key", "-out", f"{name}.csr",
           "-subj", f"/CN={name}")
        sh("openssl", "x509", "-req", "-in", f"{name}.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
           "-out", f"{name}.crt", "-days", "2", "-extfile", "ext.cnf")
    return d


def test_tls_listener(tmp_path, pki):
    async def go():
        rx = Receiver(rx_cfg(tmp_path, allow_plaintext=False, tls_cert=str(pki / "server.crt"),
                             tls_key=str(pki / "server.key")))
        await rx.start()
        ctx = ssl.create_default_context(cafile=str(pki / "ca.crt"))
        await send(rx.port, b"devid=FGTLS a=1\ndevid=FGTLS a=2\n", ssl_ctx=ctx)
        await wait_for(lambda: rx.events == 2)
        # a plaintext client on the TLS port gets nothing stored
        try:
            await send(rx.port, b"devid=PLAIN a=1\n")
        except (ConnectionError, OSError):
            pass
        await asyncio.sleep(0.3)
        ev = rx.events
        await rx.stop()
        return ev
    assert run(go()) == 2
    k, _ = publish_all(tmp_path)
    assert sorted(k.raws()) == [b"devid=FGTLS a=1", b"devid=FGTLS a=2"]


def test_mutual_tls_requires_client_certificate(tmp_path, pki):
    async def go():
        rx = Receiver(rx_cfg(tmp_path, allow_plaintext=False, tls_cert=str(pki / "server.crt"),
                             tls_key=str(pki / "server.key"), tls_client_ca=str(pki / "ca.crt")))
        await rx.start()
        anon = ssl.create_default_context(cafile=str(pki / "ca.crt"))
        try:
            await send(rx.port, b"devid=ANON a=1\n", ssl_ctx=anon)
        except (ssl.SSLError, ConnectionError, OSError):
            pass
        await asyncio.sleep(0.3)
        assert rx.events == 0
        ok = ssl.create_default_context(cafile=str(pki / "ca.crt"))
        ok.load_cert_chain(str(pki / "client.crt"), str(pki / "client.key"))
        await send(rx.port, b"devid=MTLS a=1\n", ssl_ctx=ok)
        await wait_for(lambda: rx.events == 1)
        await rx.stop()
    run(go())
    k, _ = publish_all(tmp_path)
    assert k.raws() == [b"devid=MTLS a=1"]


def test_publish_through_real_boto3_client_to_moto_kinesis(tmp_path, monkeypatch):
    boto3 = pytest.importorskip("boto3")
    moto = pytest.importorskip("moto")
    for k_, v in (("AWS_ACCESS_KEY_ID", "testing"), ("AWS_SECRET_ACCESS_KEY", "testing"),
                  ("AWS_SESSION_TOKEN", "testing"), ("AWS_DEFAULT_REGION", "ap-south-1")):
        monkeypatch.setenv(k_, v)
    lines = [l.encode() for l in fx.generate(2500, pad_to=700)]

    async def go():
        rx = Receiver(rx_cfg(tmp_path))
        await rx.start()
        await send(rx.port, b"".join(l + b"\n" for l in lines))
        await wait_for(lambda: rx.events == len(lines))
        await rx.stop()
    run(go())
    with moto.mock_aws():
        client = boto3.client("kinesis", region_name="ap-south-1")
        client.create_stream(StreamName="test-stream", ShardCount=4)
        client.get_waiter("stream_exists").wait(StreamName="test-stream")
        _, pub = publish_all(tmp_path, client=client, max_record_bytes=64 * 1024)
        assert pub.m["failed_records_total"] == 0 and pub.m["published_events_total"] == len(lines)
        got, keys_by_shard = [], {}
        for shard in client.list_shards(StreamName="test-stream")["Shards"]:
            it = client.get_shard_iterator(StreamName="test-stream", ShardId=shard["ShardId"],
                                           ShardIteratorType="TRIM_HORIZON")["ShardIterator"]
            while it:
                resp = client.get_records(ShardIterator=it, Limit=1000)
                for rec in resp["Records"]:
                    keys_by_shard.setdefault(rec["PartitionKey"], set()).add(shard["ShardId"])
                    for line in rec["Data"][:-1].split(b"\n"):
                        got.append(envelope.raw_bytes(json.loads(line)))
                if not resp["Records"]:
                    break
                it = resp.get("NextShardIterator")
    assert sorted(got) == sorted(lines)
    assert all(len(s) == 1 for s in keys_by_shard.values())   # a firewall always maps to one shard
    assert len(list_segments(tmp_path)) == 1
