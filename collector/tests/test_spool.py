import asyncio
import os

import pytest

from helpers import run
from soc_collector.spool import (MAGIC, Position, SpoolReader, SpoolWriter, list_segments, read_checkpoint,
                                 scan_valid_length, seg_name, spool_stats)


def writer(tmp, **kw):
    kw.setdefault("min_free_bytes", 0)
    kw.setdefault("capacity_bytes", 1 << 30)
    kw.setdefault("linger_ms", 0)
    return SpoolWriter(tmp, **kw)


def read_all(tmp, **kw):
    r = SpoolReader(tmp, **kw)
    out = []
    while True:
        recs, end = r.read_batch()
        if not recs:
            break
        out += recs
        r.commit(end)
    r.close()
    return out


def test_append_then_read_in_order(tmp_path):
    recs = [f"record-{i}".encode() for i in range(1000)]

    async def go():
        w = writer(tmp_path)
        await w.start()
        await w.append(recs[:500])
        await w.append(recs[500:])
        await w.close()
        return w
    w = run(go())
    assert w.records_written == 1000 and w.fsyncs >= 2
    assert read_all(tmp_path) == recs


def test_append_returns_only_after_data_is_on_disk(tmp_path):
    async def go():
        w = writer(tmp_path)
        await w.start()
        await w.append([b"durable"])
        # visible to an independent reader immediately after append() returns
        seq, path = list_segments(tmp_path)[-1]
        assert scan_valid_length(path) == (len(MAGIC) + 8 + 7, 1)
        await w.close()
    run(go())


def test_rotation_and_cross_segment_read(tmp_path):
    recs = [os.urandom(900) for _ in range(300)]

    async def go():
        w = writer(tmp_path, segment_max_bytes=20_000)
        await w.start()
        for i in range(0, 300, 7):
            await w.append(recs[i:i + 7])
        await w.close()
    run(go())
    assert len(list_segments(tmp_path)) > 5
    assert read_all(tmp_path) == recs
    assert len(list_segments(tmp_path)) == 1  # published segments pruned, active one kept


def test_torn_tail_is_truncated_on_restart_and_earlier_data_survives(tmp_path):
    async def first():
        w = writer(tmp_path)
        await w.start()
        await w.append([b"one", b"two"])
        await w.close()
    run(first())
    _, path = list_segments(tmp_path)[-1]
    good = path.stat().st_size
    with open(path, "ab") as f:          # simulate a crash in the middle of a write
        f.write(b"\x00\x00\x00\x40\xde\xad\xbe\xefpartial-payload")

    async def second():
        w = writer(tmp_path)
        await w.start()
        await w.append([b"three"])
        await w.close()
        return w
    w = run(second())
    assert w.recovered_truncated_bytes == 23 and path.stat().st_size == good
    assert read_all(tmp_path) == [b"one", b"two", b"three"]


def test_reader_resumes_from_checkpoint_after_restart(tmp_path):
    async def go():
        w = writer(tmp_path)
        await w.start()
        await w.append([f"r{i}".encode() for i in range(10)])
        await w.close()
    run(go())
    r = SpoolReader(tmp_path)
    recs, end = r.read_batch(max_records=4)
    assert recs == [b"r0", b"r1", b"r2", b"r3"]
    r.commit(end)
    recs2, _ = r.read_batch(max_records=3)   # read but NOT committed (crash before commit)
    assert recs2 == [b"r4", b"r5", b"r6"]
    r.close()
    r = SpoolReader(tmp_path)                 # restart
    recs3, _ = r.read_batch()
    assert recs3[0] == b"r4" and len(recs3) == 6  # uncommitted records are delivered again
    r.close()


def test_reader_waits_on_incomplete_tail_of_active_segment(tmp_path):
    async def go():
        w = writer(tmp_path)
        await w.start()
        await w.append([b"complete"])
        _, path = list_segments(tmp_path)[-1]
        with open(path, "ab") as f:
            f.write(b"\x00\x00\x00\x10\x00\x00")    # half a header, as seen mid-write
        r = SpoolReader(tmp_path)
        recs, end = r.read_batch()
        assert recs == [b"complete"]
        r.commit(end)
        assert r.read_batch()[0] == [] and r.quarantined_segments == 0
        r.close()
        w._closing = True
        w._wake.set()
        await w._task
        os.close(w._fd)
        w._lock.release()
    run(go())


def test_corrupt_sealed_segment_is_quarantined_not_skipped_silently(tmp_path):
    async def go():
        w = writer(tmp_path, segment_max_bytes=200)
        await w.start()
        for i in range(6):
            await w.append([f"record-{i}-".encode() + b"x" * 150])
        await w.close()
    run(go())
    segs = list_segments(tmp_path)
    victim_seq, victim = segs[1]
    data = bytearray(victim.read_bytes())
    data[-5] ^= 0xFF                                   # flip a payload bit
    victim.write_bytes(bytes(data))
    r = SpoolReader(tmp_path)
    got = []
    while True:
        recs, end = r.read_batch()
        if not recs and end == r.pos:
            break
        got += recs
        r.commit(end)
    assert r.quarantined_segments == 1
    assert (tmp_path / "quarantine" / seg_name(victim_seq)).exists()
    assert (tmp_path / "quarantine" / (seg_name(victim_seq) + ".json")).exists()
    # two records per segment: the one before the corruption is delivered, the corrupt one is not
    assert [g[:9] for g in got] == [b"record-0-", b"record-1-", b"record-2-", b"record-4-", b"record-5-"]
    # ...and it is recoverable only if its bytes are intact (here they are not)
    from soc_collector.replay import salvage_records
    recovered, skipped = salvage_records(tmp_path / "quarantine" / seg_name(victim_seq), 175)
    assert recovered == [] and skipped > 0
    r.close()


def test_full_spool_blocks_append_and_resumes_without_loss(tmp_path):
    async def go():
        w = writer(tmp_path, capacity_bytes=100_000, segment_max_bytes=10_000, hard_limit_ratio=0.9)
        await w.start()
        sent = []
        async def produce():
            for i in range(200):
                rec = f"{i:05d}".encode() + b"y" * 995
                await w.append([rec])
                sent.append(rec)
        task = asyncio.create_task(produce())
        await asyncio.sleep(1.5)
        assert w.blocked and not task.done()          # backpressure, not data loss
        stalled_at = len(sent)
        assert 80 <= stalled_at <= 95
        st = spool_stats(tmp_path, 100_000, 0.9)
        assert st.level in ("emergency", "full") and st.utilization <= 0.9   # never past the hard limit
        got = []
        r = SpoolReader(tmp_path)
        while not task.done() or True:
            recs, end = r.read_batch()
            if recs:
                got += recs
                r.commit(end)                         # frees space -> writer resumes
            elif task.done():
                break
            await asyncio.sleep(0.05)
        await task
        recs, end = r.read_batch()
        got += recs
        r.close()
        await w.close()
        assert got == sent and len(got) == 200
        assert not w.blocked and w.blocked_seconds > 0
    run(go())


def test_utilization_levels(tmp_path):
    async def go(n):
        w = writer(tmp_path, capacity_bytes=100_000, segment_max_bytes=1 << 20, hard_limit_ratio=0.99)
        await w.start()
        await w.append([b"z" * 992] * n)
        await w.close()
    levels = []
    for n in (10, 52, 15, 10):                        # cumulative ~10%, 62%, 77%, 87%
        run(go(n))
        levels.append(spool_stats(tmp_path, 100_000, 0.99).level)
    assert levels == ["ok", "warning", "critical", "emergency"]


def test_retained_published_segments_and_space_pressure(tmp_path):
    async def go():
        w = writer(tmp_path, segment_max_bytes=5_000)
        await w.start()
        for i in range(30):
            await w.append([b"k" * 1000])
        await w.close()
    run(go())
    out = read_all(tmp_path, retain_published_bytes=12_000)
    assert len(out) == 30
    st = spool_stats(tmp_path, 1 << 30)
    assert 0 < st.retained_bytes <= 12_000 and st.pending_bytes <= len(MAGIC)

    async def pressure():
        w = writer(tmp_path, capacity_bytes=1 << 30)
        await w.start()
        assert w._free_published() is True            # writer may free published data under pressure
        await w.close()
    before = len(list_segments(tmp_path))
    run(pressure())
    assert len(list_segments(tmp_path)) == before     # one removed, one new active segment created


def test_single_writer_and_single_publisher_locks(tmp_path):
    async def go():
        w = writer(tmp_path)
        await w.start()
        with pytest.raises(RuntimeError):
            writer(tmp_path).open()
        await w.close()
    run(go())
    r = SpoolReader(tmp_path)
    with pytest.raises(RuntimeError):
        SpoolReader(tmp_path)
    r.close()


def test_checkpoint_is_atomic_file(tmp_path):
    r = SpoolReader(tmp_path)
    r.commit(Position(3, 99))
    assert read_checkpoint(tmp_path) == Position(3, 99)
    assert not (tmp_path / "state" / "checkpoint.json.tmp").exists()
    r.close()
