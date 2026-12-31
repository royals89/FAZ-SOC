"""Failure injection. Loss is MEASURED and printed, never assumed to be zero."""
import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from botocore.exceptions import EndpointConnectionError

from helpers import FakeKinesis, pub_cfg, run, rx_cfg, spool_cfg
from soc_collector import envelope
from soc_collector.publisher import Publisher
from soc_collector.receiver import Receiver
from soc_collector.spool import SpoolReader, spool_stats
from test_integration import publish_all, send, wait_for

ROOT = Path(__file__).resolve().parent.parent


def line(i: int, tag: str = "a") -> bytes:
    return b'devid="FGTEST%s" seq=%d pad="%s"\n' % (tag.encode(), i, b"p" * 400)


def seqs(tmp, tag=None):
    """Sequence numbers found in the spool, in stored order."""
    r = SpoolReader(tmp)
    out = []
    while True:
        recs, end = r.read_batch()
        if not recs:
            break
        for p in recs:
            raw = envelope.raw_bytes(json.loads(envelope.unpack(p)[1]))
            if tag is None or (b"FGTEST" + tag.encode()) in raw:
                out.append(int(raw.split(b"seq=")[1].split(b" ")[0]))
        r.pos = end
    r.close()
    return out


def test_aws_outage_spools_then_delivers_everything(tmp_path):
    """Kinesis unreachable (Direct Connect / endpoint outage): intake continues, delivery resumes."""
    down = EndpointConnectionError(endpoint_url="https://kinesis.ap-south-1.amazonaws.com")
    k = FakeKinesis([("raise", down)] * 50)
    n = 5000

    async def go():
        rx = Receiver(rx_cfg(tmp_path))
        await rx.start()
        pub = Publisher(pub_cfg(tmp_path), k, sleep=lambda s: time.sleep(0.01))
        loop = asyncio.get_running_loop()
        fut = loop.run_in_executor(None, pub.run_forever)
        await send(rx.port, b"".join(line(i) for i in range(n)))
        await wait_for(lambda: rx.events == n)                # intake unaffected by the outage
        await wait_for(lambda: pub.m["published_events_total"] == n, timeout=30)
        m = pub.metrics()
        pub.stop_event.set()
        await fut
        await rx.stop()
        return m
    m = run(go())
    got = sorted(int(r.split(b"seq=")[1].split(b" ")[0]) for r in k.raws())
    assert got == list(range(n))                              # complete, no duplicates
    assert m["request_errors_total"] == 50 and m["delivery_status"] == "ok"


def test_kinesis_throttling_of_individual_records(tmp_path):
    script = [("fail", list(range(0, 40, 2)))] * 6 + [("fail", [0])] * 3
    k = FakeKinesis(script)
    n = 4000

    async def go():
        rx = Receiver(rx_cfg(tmp_path))
        await rx.start()
        data = b"".join(b'devid="FG%03d" seq=%d\n' % (i % 40, i) for i in range(n))
        await send(rx.port, data)
        await wait_for(lambda: rx.events == n)
        await rx.stop()
    run(go())
    _, pub = publish_all(tmp_path, client=k)
    got = sorted(int(r.split(b"seq=")[1]) for r in k.raws())
    assert got == list(range(n))
    assert pub.m["throttled_records_total"] > 0 and pub.m["retries_total"] >= 6


def test_spool_full_applies_backpressure_end_to_end(tmp_path):
    """Publisher stopped and spool at its hard limit: the sender is held back, nothing is dropped."""
    n = 40_000                                                 # ~18 MB (more than loopback socket buffers) into a 400 KB spool
    cap = 400_000
    scfg = spool_cfg(tmp_path, capacity_bytes=cap, segment_max_bytes=50_000, hard_limit_ratio=0.9)

    async def go():
        rx = Receiver(rx_cfg(tmp_path, spool=scfg, read_chunk_bytes=8192))
        await rx.start()
        sender = asyncio.create_task(send(rx.port, b"".join(line(i) for i in range(n)), chunk=4096))
        await wait_for(lambda: rx.spool.blocked, timeout=20)
        await asyncio.sleep(1.0)
        stalled = rx.events
        assert 0 < stalled < n and not sender.done()          # sender is blocked by TCP flow control
        st = spool_stats(tmp_path, cap, 0.9)
        assert st.utilization <= 0.9
        ok, reason = rx.healthy()
        assert not ok and "full" in reason
        # outage ends: publisher drains, intake resumes on its own
        k = FakeKinesis()
        pub = Publisher(pub_cfg(tmp_path, spool=scfg, window_bytes=64_000), k, sleep=lambda s: None)
        fut = asyncio.get_running_loop().run_in_executor(None, pub.run_forever)
        await asyncio.wait_for(sender, 60)
        await wait_for(lambda: pub.m["published_events_total"] == n, timeout=60)
        pub.stop_event.set()
        await fut
        blocked_s = rx.spool.blocked_seconds
        await rx.stop()
        return k, stalled, blocked_s
    k, stalled, blocked_s = run(go())
    got = sorted(int(r.split(b"seq=")[1].split(b" ")[0]) for r in k.raws())
    assert got == list(range(n))
    print(f"\n[measured] spool-full: intake stalled at {stalled}/{n} events for >= {blocked_s:.1f}s; "
          f"delivered {len(got)}/{n}, lost 0, duplicates 0")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _spawn_receiver(tmp, port):
    env = dict(os.environ, SOC_COLLECTOR_PORT=str(port), SOC_LISTEN_HOST="127.0.0.1",
               SOC_FAZ_SOURCES='{"faz-test": ["127.0.0.1/32"]}', SOC_ALLOW_PLAINTEXT="true",
               SOC_SPOOL_DIR=str(tmp), SOC_SPOOL_MIN_FREE_BYTES="0", SOC_SPOOL_CAPACITY_BYTES=str(1 << 30),
               SOC_RECEIVER_HEALTH_PORT=str(_free_port()), PYTHONPATH=str(ROOT), SOC_SPOOL_SEGMENT_BYTES="2000000")
    p = subprocess.Popen([sys.executable, "-m", "soc_collector.receiver"], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return p
        except OSError:
            if p.poll() is not None:
                raise AssertionError(p.stderr.read().decode())
            time.sleep(0.05)
    raise AssertionError("receiver did not start")


def _blast(port, tag, seconds=None, count=None):
    """Send numbered lines; return how many were handed to the kernel before the connection died."""
    s = socket.create_connection(("127.0.0.1", port))
    sent = 0
    end = time.time() + seconds if seconds else None
    try:
        while (end and time.time() < end) or (count and sent < count):
            s.sendall(b"".join(line(i, tag) for i in range(sent, sent + 50)))
            sent += 50
    except OSError:
        pass
    finally:
        try:
            s.close()
        except OSError:
            pass
    return sent


def test_collector_crash_sigkill_then_restart(tmp_path):
    """kill -9 during intake. After restart the spool must be readable, with no gaps and no
    duplicates in what was stored; the in-flight loss is measured."""
    port = _free_port()
    p = _spawn_receiver(tmp_path, port)
    import threading
    result = {}
    t = threading.Thread(target=lambda: result.update(sent=_blast(port, "a", seconds=30)))
    t.start()
    time.sleep(1.5)
    p.send_signal(signal.SIGKILL)
    p.wait()
    t.join()
    sent_a = result["sent"]

    p2 = _spawn_receiver(tmp_path, port)                       # restart on the same spool
    sent_b = _blast(port, "b", count=2000)
    time.sleep(1.0)
    p2.send_signal(signal.SIGTERM)                             # graceful stop
    assert p2.wait(timeout=40) == 0, p2.stderr.read().decode()[-2000:]

    a, b = seqs(tmp_path, "a"), seqs(tmp_path, "b")
    assert a == list(range(len(a)))                            # contiguous prefix: no gap, no duplicate, no corruption
    assert b == list(range(sent_b))                            # everything sent after restart is stored
    assert len(a) > 0
    lost = sent_a - len(a)
    print(f"\n[measured] SIGKILL: {sent_a} events handed to TCP before the crash, {len(a)} durable, "
          f"{lost} in flight and not stored ({lost * 100 / max(sent_a, 1):.2f}%); spool intact after restart; "
          f"post-restart {len(b)}/{sent_b} stored")


def test_graceful_shutdown_stores_everything_it_read(tmp_path):
    port = _free_port()
    p = _spawn_receiver(tmp_path, port)
    import threading
    result = {}
    t = threading.Thread(target=lambda: result.update(sent=_blast(port, "g", seconds=30)))
    t.start()
    time.sleep(1.0)
    t0 = time.time()
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=40) == 0, p.stderr.read().decode()[-2000:]
    assert time.time() - t0 < 10                               # stops promptly even while data keeps arriving
    t.join()
    g = seqs(tmp_path, "g")
    assert g == list(range(len(g))) and len(g) > 0
    print(f"\n[measured] SIGTERM: {result['sent']} events handed to TCP, {len(g)} durable at clean exit "
          f"({result['sent'] - len(g)} were still in the socket when the listener closed)")


def test_duplicate_delivery_is_identifiable_by_event_id(tmp_path):
    k = FakeKinesis(["short"])                                # ambiguous reply forces a resend
    n = 1000

    async def go():
        rx = Receiver(rx_cfg(tmp_path))
        await rx.start()
        await send(rx.port, b"".join(line(i) for i in range(n)))
        await wait_for(lambda: rx.events == n)
        await rx.stop()
    run(go())
    publish_all(tmp_path, client=k)
    envs = k.envelopes()
    assert len(envs) > n                                      # duplicates were delivered...
    by_id = {}
    for e in envs:
        by_id.setdefault(e["event_id"], set()).add(e["raw_sha256"])
    assert len(by_id) == n and all(len(v) == 1 for v in by_id.values())   # ...and collapse exactly by event_id


def test_link_loss_resets_connections_mid_message_then_traffic_resumes(tmp_path):
    """Direct Connect drop as the collector sees it: established connections die without a clean close,
    one of them in the middle of a line, and the sender reconnects later. Everything that arrived
    complete is stored once; the cut-off line is kept and flagged, not silently dropped or merged."""
    import struct
    port = _free_port()
    p = _spawn_receiver(tmp_path, port)
    try:
        conns = [socket.create_connection(("127.0.0.1", port)) for _ in range(3)]
        for i in range(300):
            conns[i % 3].sendall(line(i, "a"))
        conns[0].sendall(b'devid="FGTESTa" seq=9999 pad="cut-off-in-the-mid')          # no newline: the link dies here
        time.sleep(0.5)
        for c in conns:                                                                  # RST, not FIN
            c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            c.close()
        time.sleep(1.0)                                                                  # outage
        sent_b = _blast(port, "b", count=500)                                            # link is back, sender reconnects
        time.sleep(1.0)
    finally:
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=40) == 0, p.stderr.read().decode()[-2000:]

    r = SpoolReader(tmp_path)
    envs = []
    while True:
        recs, end = r.read_batch()
        if not recs:
            break
        envs += [json.loads(envelope.unpack(x)[1]) for x in recs]
        r.pos = end
    r.close()
    raws = [envelope.raw_bytes(e) for e in envs]
    a = sorted(int(x.split(b"seq=")[1].split(b" ")[0]) for x in raws if b"FGTESTa" in x and b"seq=9999" not in x)
    b = [int(x.split(b"seq=")[1].split(b" ")[0]) for x in raws if b"FGTESTb" in x]
    assert a == list(range(300)), "every complete line sent before the drop is stored exactly once"
    assert b == list(range(sent_b)), "traffic after reconnection is stored in order"
    cut = [e for e in envs if b"seq=9999" in envelope.raw_bytes(e)]
    assert len(cut) == 1 and cut[0].get("truncated") is True, "the cut-off line is kept and flagged as truncated"
    assert len({e["event_id"] for e in envs}) == len(envs)
    print(f"\n[measured] link loss: 300/300 complete lines stored, 1 cut-off line kept and flagged, {len(b)}/{sent_b} stored after reconnect")
