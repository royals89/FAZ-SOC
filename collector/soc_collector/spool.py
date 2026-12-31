"""Durable on-disk spool: a segmented write-ahead log shared by two processes.

    receiver  --append+fsync-->  seg-*.wal  --read-->  publisher  --checkpoint-->

Guarantees
----------
* ``SpoolWriter.append`` returns only after the records are written AND fsync'd.
  The receiver does not read more from a connection until then, so nothing is
  ever "accepted" that is not on disk.
* Records carry a CRC. A torn tail left by a crash is truncated on restart
  (those bytes were never acknowledged to anyone).
* When the spool reaches its hard limit, ``append`` blocks (backpressure). It
  never deletes unpublished data to make room.
* The reader never skips data silently: a corrupt sealed segment is moved to
  ``quarantine/`` with a sidecar describing it, and counted.

Layout
------
    <dir>/seg-<20-digit seq>.wal     8-byte magic, then records: u32 len, u32 crc32, payload
    <dir>/state/checkpoint.json      publisher position {seq, offset}
    <dir>/quarantine/                corrupt segments
    <dir>/deadletter/                messages that cannot be published as-is
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import struct
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("soc.spool")

MAGIC = b"SOCWAL01"
_HDR = struct.Struct(">II")
MAX_RECORD = 8 * 1024 * 1024
_SEG_PREFIX, _SEG_SUFFIX = "seg-", ".wal"

WARNING, CRITICAL, EMERGENCY = 0.60, 0.75, 0.85


def seg_name(seq: int) -> str:
    return f"{_SEG_PREFIX}{seq:020d}{_SEG_SUFFIX}"


def list_segments(directory: Path) -> list[tuple[int, Path]]:
    out = []
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return []
    for n in names:
        if n.startswith(_SEG_PREFIX) and n.endswith(_SEG_SUFFIX):
            try:
                out.append((int(n[len(_SEG_PREFIX) : -len(_SEG_SUFFIX)]), directory / n))
            except ValueError:
                continue
    out.sort()
    return out


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def encode_record(payload: bytes) -> bytes:
    return _HDR.pack(len(payload), zlib.crc32(payload)) + payload


def scan_valid_length(path: Path) -> tuple[int, int]:
    """Return (byte length of the valid prefix, number of valid records)."""
    size = path.stat().st_size
    with open(path, "rb") as f:
        if f.read(len(MAGIC)) != MAGIC:
            return 0, 0
        pos, count = len(MAGIC), 0
        while True:
            hdr = f.read(_HDR.size)
            if len(hdr) < _HDR.size:
                break
            length, crc = _HDR.unpack(hdr)
            if length > MAX_RECORD or pos + _HDR.size + length > size:
                break
            payload = f.read(length)
            if len(payload) < length or zlib.crc32(payload) != crc:
                break
            pos += _HDR.size + length
            count += 1
    return pos, count


@dataclass(frozen=True)
class Position:
    seq: int
    offset: int

    def as_dict(self) -> dict:
        return {"seq": self.seq, "offset": self.offset}


def read_checkpoint(directory: Path) -> Position | None:
    try:
        d = json.loads((directory / "state" / "checkpoint.json").read_text())
        return Position(int(d["seq"]), int(d["offset"]))
    except FileNotFoundError:
        return None


def write_checkpoint(directory: Path, pos: Position) -> None:
    state = directory / "state"
    state.mkdir(parents=True, exist_ok=True)
    tmp = state / "checkpoint.json.tmp"
    with open(tmp, "w") as f:
        json.dump({**pos.as_dict(), "updated": time.time()}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, state / "checkpoint.json")
    _fsync_dir(state)


@dataclass
class SpoolStats:
    capacity_bytes: int
    total_bytes: int      # all segments on disk (pending + retained)
    pending_bytes: int    # not yet confirmed by Kinesis
    retained_bytes: int   # published, kept for replay
    free_bytes: int       # filesystem free space
    segments: int
    utilization: float    # pending / capacity
    level: str            # ok | warning | critical | emergency | full

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def spool_stats(directory: Path, capacity_bytes: int, hard_limit_ratio: float = 0.95,
                min_free_bytes: int = 0) -> SpoolStats:
    segs = list_segments(directory)
    ckpt = read_checkpoint(directory)
    total = pending = 0
    for seq, path in segs:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            continue
        total += size
        if ckpt is None or seq > ckpt.seq:
            pending += size
        elif seq == ckpt.seq:
            pending += max(0, size - ckpt.offset)
    st = os.statvfs(directory)
    free = st.f_bavail * st.f_frsize
    cap = capacity_bytes or int(st.f_blocks * st.f_frsize * 0.95)
    util = pending / cap if cap else 1.0
    if util >= hard_limit_ratio or free <= min_free_bytes:
        level = "full"
    elif util >= EMERGENCY:
        level = "emergency"
    elif util >= CRITICAL:
        level = "critical"
    elif util >= WARNING:
        level = "warning"
    else:
        level = "ok"
    return SpoolStats(cap, total, pending, total - pending, free, len(segs), round(util, 6), level)


class _Lock:
    """Advisory single-instance lock (one writer, one publisher)."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o660)
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self._fd)
            raise RuntimeError(f"another process holds {path}") from None

    def release(self) -> None:
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)


class SpoolWriter:
    """Single-writer, group-commit appender used by the receiver (asyncio)."""

    def __init__(self, directory: str | os.PathLike, *, segment_max_bytes: int = 64 * 1024 * 1024,
                 capacity_bytes: int = 0, hard_limit_ratio: float = 0.95,
                 min_free_bytes: int = 1024**3, linger_ms: float = 2.0) -> None:
        self.dir = Path(directory)
        self.segment_max_bytes = segment_max_bytes
        self.capacity_bytes = capacity_bytes
        self.hard_limit_ratio = hard_limit_ratio
        self.min_free_bytes = min_free_bytes
        self.linger = linger_ms / 1000.0
        self._pending: list[tuple[list[bytes], asyncio.Future]] = []
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._fd: int | None = None
        self._seq = 0
        self._size = 0
        self._lock: _Lock | None = None
        self._closing = False
        self._stats: SpoolStats | None = None
        self._stats_at = 0.0
        self._since_stats = 0  # bytes written since the cached stats were taken
        # counters
        self.records_written = 0
        self.bytes_written = 0
        self.fsyncs = 0
        self.write_errors = 0
        self.blocked = False
        self.blocked_seconds = 0.0
        self.recovered_truncated_bytes = 0
        self.last_write_ts: float | None = None

    # -- lifecycle -------------------------------------------------------------
    def open(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        for sub in ("state", "quarantine", "deadletter"):
            (self.dir / sub).mkdir(exist_ok=True)
        self._lock = _Lock(self.dir / "state" / "writer.lock")
        segs = list_segments(self.dir)
        if segs:
            last_seq, last_path = segs[-1]
            valid, _ = scan_valid_length(last_path)
            size = last_path.stat().st_size
            if valid == 0 and size >= len(MAGIC):
                pass  # not a spool segment / bad magic: left untouched for the reader to quarantine
            elif valid < size:
                # Torn tail from a crash: these bytes were never fsync-acknowledged.
                self.recovered_truncated_bytes = size - valid
                log.warning("truncating torn tail of %s: %d bytes", last_path.name, size - valid)
                with open(last_path, "r+b") as f:
                    f.truncate(max(valid, 0))
                    f.flush()
                    os.fsync(f.fileno())
            self._seq = last_seq
        ckpt = read_checkpoint(self.dir)
        if ckpt and ckpt.seq > self._seq:
            self._seq = ckpt.seq
        self._rotate()

    async def start(self) -> None:
        if self._fd is None:
            self.open()
        self._task = asyncio.create_task(self._run(), name="spool-writer")

    async def close(self) -> None:
        self._closing = True
        self._wake.set()
        if self._task:
            await self._task
        if self._fd is not None:
            os.fsync(self._fd)
            os.close(self._fd)
            self._fd = None
        if self._lock:
            self._lock.release()
            self._lock = None

    # -- API -------------------------------------------------------------------
    async def append(self, payloads: list[bytes]) -> None:
        """Durably append records. Returns after write + fsync. Blocks while the spool is full."""
        if not payloads:
            return
        if self._closing:
            raise RuntimeError("spool is closing")
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending.append((payloads, fut))
        self._wake.set()
        await fut

    def stats(self, max_age: float = 1.0) -> SpoolStats:
        now = time.monotonic()
        if self._stats is None or now - self._stats_at > max_age:
            self._stats = spool_stats(self.dir, self.capacity_bytes, self.hard_limit_ratio, self.min_free_bytes)
            self._stats_at = now
            self._since_stats = 0
        return self._stats

    # -- internals -------------------------------------------------------------
    def _rotate(self) -> None:
        if self._fd is not None:
            os.fsync(self._fd)
            os.close(self._fd)
        self._seq += 1
        path = self.dir / seg_name(self._seq)
        self._fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_APPEND, 0o660)
        os.write(self._fd, MAGIC)
        os.fsync(self._fd)
        _fsync_dir(self.dir)
        self._size = len(MAGIC)

    def _write_sync(self, blob: bytes) -> None:
        assert self._fd is not None
        start = self._size
        try:
            view = memoryview(blob)
            while view:
                n = os.write(self._fd, view)
                view = view[n:]
            os.fsync(self._fd)
        except OSError:
            # Roll the file back so a retry cannot leave a half record in the middle.
            try:
                os.ftruncate(self._fd, start)
            except OSError:
                pass
            raise
        self._size = start + len(blob)
        self.fsyncs += 1
        if self._size >= self.segment_max_bytes:
            self._rotate()

    def _free_published(self) -> bool:
        """Under space pressure, drop already-published (retained) segments. Never touches pending data."""
        ckpt = read_checkpoint(self.dir)
        if not ckpt:
            return False
        for seq, path in list_segments(self.dir):
            if seq < ckpt.seq:
                try:
                    path.unlink()
                    log.warning("space pressure: removed published segment %s", path.name)
                    return True
                except FileNotFoundError:
                    continue
        return False

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            if not self._pending:
                if self._closing:
                    return
                self._wake.clear()
                await self._wake.wait()
                continue
            if self.linger:
                await asyncio.sleep(self.linger)  # group commit window

            st = self.stats(max_age=0.5)
            incoming = sum(len(p) + _HDR.size for payloads, _ in self._pending for p in payloads)
            projected = st.pending_bytes + self._since_stats + incoming
            if st.level != "full" and projected >= self.hard_limit_ratio * st.capacity_bytes:
                self._stats = None           # cached figure is stale: re-measure before deciding
                st = self.stats()
                if st.pending_bytes + incoming >= self.hard_limit_ratio * st.capacity_bytes:
                    st.level = "full"
            if st.level == "full":
                if st.retained_bytes and self._free_published():
                    self._stats = None
                    continue
                if not self.blocked:
                    log.error("spool FULL (%.1f%% pending, %d bytes free): applying backpressure",
                              st.utilization * 100, st.free_bytes)
                self.blocked = True
                self.blocked_seconds += 0.5
                if self._closing:
                    for _, fut in self._pending:
                        if not fut.done():
                            fut.set_exception(RuntimeError("spool full during shutdown; data not accepted"))
                    self._pending.clear()
                    return
                await asyncio.sleep(0.5)
                self._stats = None
                continue
            if self.blocked:
                log.warning("spool below hard limit again: resuming intake")
                self.blocked = False

            batch, self._pending = self._pending, []
            blob = b"".join(encode_record(p) for payloads, _ in batch for p in payloads)
            try:
                await loop.run_in_executor(None, self._write_sync, blob)
            except OSError as e:
                self.write_errors += 1
                log.error("spool write failed (%s); will retry, data NOT acknowledged", e)
                self._pending = batch + self._pending
                await asyncio.sleep(1.0)
                self._stats = None
                continue
            n = sum(len(payloads) for payloads, _ in batch)
            self.records_written += n
            self.bytes_written += len(blob)
            self._since_stats += len(blob)
            self.last_write_ts = time.time()
            for _, fut in batch:
                if not fut.done():
                    fut.set_result(None)


class SpoolReader:
    """Sequential reader + checkpoint owner used by the publisher (synchronous)."""

    def __init__(self, directory: str | os.PathLike, *, retain_published_bytes: int = 0) -> None:
        self.dir = Path(directory)
        self.retain_published_bytes = retain_published_bytes
        for sub in ("state", "quarantine", "deadletter"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self._lock: _Lock | None = _Lock(self.dir / "state" / "publisher.lock")
        self.quarantined_segments = 0
        self.records_read = 0
        ckpt = read_checkpoint(self.dir)
        if ckpt is None:
            segs = list_segments(self.dir)
            ckpt = Position(segs[0][0], len(MAGIC)) if segs else Position(0, len(MAGIC))
        self.pos = ckpt

    def close(self) -> None:
        if self._lock:
            self._lock.release()
            self._lock = None

    def _next_segment(self, after: int) -> int | None:
        for seq, _ in list_segments(self.dir):
            if seq > after:
                return seq
        return None

    def _quarantine(self, seq: int, offset: int, reason: str) -> None:
        src = self.dir / seg_name(seq)
        dst = self.dir / "quarantine" / src.name
        try:
            os.replace(src, dst)
        except FileNotFoundError:
            return
        (self.dir / "quarantine" / (src.name + ".json")).write_text(json.dumps({
            "seq": seq, "corrupt_at_offset": offset, "reason": reason, "ts": time.time(),
            "note": "bytes before corrupt_at_offset were already delivered to the publisher",
        }))
        self.quarantined_segments += 1
        log.error("QUARANTINED %s at offset %d: %s", src.name, offset, reason)

    def read_batch(self, max_bytes: int = 4 * 1024 * 1024, max_records: int = 50_000) -> tuple[list[bytes], Position]:
        """Return (payloads, end position). Does not move the checkpoint; call commit(end)."""
        out: list[bytes] = []
        got = 0
        pos = self.pos
        while got < max_bytes and len(out) < max_records:
            path = self.dir / seg_name(pos.seq)
            if not path.exists():
                nxt = self._next_segment(pos.seq)
                if nxt is None:
                    break
                pos = Position(nxt, len(MAGIC))
                continue
            newer = self._next_segment(pos.seq)  # listed BEFORE reading: if set, this segment is sealed
            with open(path, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                if pos.offset <= len(MAGIC):
                    head = f.read(len(MAGIC))
                    if len(head) < len(MAGIC) and newer is None:
                        break  # header not written yet
                    if head != MAGIC:
                        if newer is None:
                            break
                        self._quarantine(pos.seq, 0, "bad magic")
                        pos = Position(newer, len(MAGIC))
                        continue
                    pos = Position(pos.seq, len(MAGIC))
                f.seek(pos.offset)
                bad: str | None = None
                while got < max_bytes and len(out) < max_records:
                    hdr = f.read(_HDR.size)
                    if not hdr:
                        break
                    if len(hdr) < _HDR.size:
                        bad = "partial record header"
                        break
                    length, crc = _HDR.unpack(hdr)
                    if length > MAX_RECORD:
                        bad = f"record length {length} exceeds limit"
                        break
                    payload = f.read(length)
                    if len(payload) < length:
                        bad = "partial record payload"
                        break
                    if zlib.crc32(payload) != crc:
                        bad = "crc mismatch"
                        break
                    out.append(payload)
                    got += length
                    pos = Position(pos.seq, pos.offset + _HDR.size + length)
            if got >= max_bytes or len(out) >= max_records:
                break
            if bad:
                if newer is None:
                    break  # active segment: an in-flight write; retry on the next call
                if out and pos != self.pos:
                    break  # deliver what precedes the corruption first
                self._quarantine(pos.seq, pos.offset, bad)
                pos = Position(newer, len(MAGIC))
                continue
            # clean end of this segment
            if newer is None or pos.offset < size:
                if newer is None:
                    break
                continue
            pos = Position(newer, len(MAGIC))
        self.records_read += len(out)
        return out, pos

    def commit(self, pos: Position) -> None:
        """Persist the position (everything before it is confirmed published) and prune."""
        write_checkpoint(self.dir, pos)
        self.pos = pos
        self._prune()

    def _prune(self) -> None:
        acked = [(seq, p) for seq, p in list_segments(self.dir) if seq < self.pos.seq]
        sizes = []
        for seq, p in acked:
            try:
                sizes.append((seq, p, p.stat().st_size))
            except FileNotFoundError:
                continue
        keep = sum(s for _, _, s in sizes)
        for _, p, s in sizes:  # oldest first
            if keep <= self.retain_published_bytes:
                break
            try:
                p.unlink()
            except FileNotFoundError:
                pass
            keep -= s
