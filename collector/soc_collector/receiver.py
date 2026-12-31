"""TCP/TLS syslog receiver.

One coroutine per FortiAnalyzer connection:

    read bytes -> frame -> envelope -> await spool.append (write + fsync) -> read more

The connection is not read again until the previous bytes are durable, so a
slow or full spool pushes back on the sender through TCP flow control instead
of buffering in memory or dropping. This process holds no AWS permissions.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import signal
import socket
import ssl
import time
from collections import deque

from . import __version__, envelope
from .config import ReceiverConfig
from .framing import FrameKind, Framer
from .parser import extract_device_id
from .spool import SpoolWriter

log = logging.getLogger("soc.receiver")


class Receiver:
    def __init__(self, cfg: ReceiverConfig, spool: SpoolWriter | None = None) -> None:
        self.cfg = cfg
        self.spool = spool or SpoolWriter(
            cfg.spool.directory,
            segment_max_bytes=cfg.spool.segment_max_bytes,
            capacity_bytes=cfg.spool.capacity_bytes,
            hard_limit_ratio=cfg.spool.hard_limit_ratio,
            min_free_bytes=cfg.spool.min_free_bytes,
            linger_ms=cfg.linger_ms,
        )
        self.started = time.time()
        self._server: asyncio.AbstractServer | None = None
        self._health: asyncio.AbstractServer | None = None
        self._conns: set[asyncio.Task] = set()
        self._stopping = False
        self._samples: deque[tuple[float, int, int]] = deque(maxlen=64)
        self._sampler: asyncio.Task | None = None
        # counters
        self.events = 0
        self.bytes = 0
        self.rejected_connections = 0
        self.oversize_messages = 0
        self.truncated_messages = 0
        self.connection_resets = 0
        self.no_devid = 0
        self.last_event_ts: float | None = None
        self.faz: dict[str, dict] = {
            faz_id: {"connections": 0, "events": 0, "bytes": 0, "last_event_ts": None,
                     "last_connect_ts": None, "last_disconnect_ts": None}
            for faz_id in cfg.faz_sources
        }

    # -- source validation -----------------------------------------------------
    def identify(self, peer_ip: str) -> str | None:
        try:
            addr = ipaddress.ip_address(peer_ip)
        except ValueError:
            return None
        if getattr(addr, "ipv4_mapped", None):
            addr = addr.ipv4_mapped
        for faz_id, nets in self.cfg.faz_sources.items():
            if any(addr in n for n in nets):
                return faz_id
        return None

    def _ssl_context(self) -> ssl.SSLContext | None:
        if not (self.cfg.tls_cert and self.cfg.tls_key):
            if not self.cfg.allow_plaintext:
                raise SystemExit(
                    "TLS is not configured (SOC_TLS_CERT/SOC_TLS_KEY). Plain TCP must be enabled "
                    "explicitly with SOC_ALLOW_PLAINTEXT=true; Direct Connect is not encrypted by default."
                )
            log.warning("listening WITHOUT TLS (SOC_ALLOW_PLAINTEXT=true)")
            return None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.cfg.tls_cert, self.cfg.tls_key)
        if self.cfg.tls_client_ca:
            ctx.load_verify_locations(self.cfg.tls_client_ca)
            ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx

    # -- lifecycle -------------------------------------------------------------
    async def start(self) -> None:
        await self.spool.start()
        self._server = await asyncio.start_server(
            self._on_connect, self.cfg.listen_host, self.cfg.listen_port,
            ssl=self._ssl_context(), limit=self.cfg.read_chunk_bytes, backlog=128,
        )
        if self.cfg.socket_rcvbuf:
            # Smaller kernel receive buffers = less unread data exposed to a hard crash
            # (TCP syslog has no application-level acknowledgement). Inherited by accepted sockets.
            for s in self._server.sockets:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self.cfg.socket_rcvbuf)
        self._health = await asyncio.start_server(self._on_health, self.cfg.health_host, self.cfg.health_port)
        self._sampler = asyncio.create_task(self._sample(), name="rate-sampler")
        log.info("receiver %s listening on %s:%s (framing=%s, tls=%s, mtls=%s)", __version__,
                 self.cfg.listen_host, self.port, self.cfg.framing,
                 bool(self.cfg.tls_cert), bool(self.cfg.tls_client_ca))

    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.sockets[0].getsockname()[1]

    @property
    def health_port(self) -> int:
        assert self._health is not None
        return self._health.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """Graceful shutdown: stop accepting, let in-flight appends finish, close the spool."""
        for srv in (self._server, self._health):
            if srv:
                srv.close()
        if self._sampler:
            self._sampler.cancel()
        # Connections notice the flag within a second, flush what they hold to the
        # spool and return. Bytes already read from a socket are never abandoned.
        self._stopping = True
        if self._conns:
            _, still = await asyncio.wait(self._conns, timeout=30)
            for t in still:
                log.error("connection did not drain within 30 s; cancelling")
                t.cancel()
            if still:
                await asyncio.gather(*still, return_exceptions=True)
        await self.spool.close()

    # -- connection handling -----------------------------------------------------
    async def _on_connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._conns.add(task)
        peer = writer.get_extra_info("peername") or ("?", 0)
        peer_ip = peer[0]
        faz_id = self.identify(peer_ip)
        try:
            if faz_id is None:
                self.rejected_connections += 1
                log.warning("rejected connection from unregistered source %s", peer_ip)
                return
            if len(self._conns) > self.cfg.max_connections:
                self.rejected_connections += 1
                log.warning("rejected connection from %s: connection limit %d reached", peer_ip, self.cfg.max_connections)
                return
            sock = writer.get_extra_info("socket")
            if sock is not None:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            st = self.faz[faz_id]
            st["connections"] += 1
            st["last_connect_ts"] = time.time()
            log.info("connection from %s (%s)", faz_id, peer_ip)
            try:
                await self._serve(reader, faz_id, peer_ip)
            finally:
                st["connections"] -= 1
                st["last_disconnect_ts"] = time.time()
                log.info("connection closed: %s (%s)", faz_id, peer_ip)
        except asyncio.CancelledError:
            pass
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError) as e:
            log.warning("connection error from %s: %s", peer_ip, e)
        except Exception:
            log.exception("unexpected error on connection from %s", peer_ip)
        finally:
            self._conns.discard(task)
            writer.close()

    async def _serve(self, reader: asyncio.StreamReader, faz_id: str, peer_ip: str) -> None:
        framer = Framer(self.cfg.framing, self.cfg.max_message_bytes)
        oversize = None  # open dead-letter file for a message too large to envelope
        st = self.faz[faz_id]
        while True:
            try:
                data = await asyncio.wait_for(reader.read(self.cfg.read_chunk_bytes), 1.0)
            except asyncio.TimeoutError:
                if not self._stopping:
                    continue
                data = b""  # shutting down: flush buffered bytes, then leave
            except (ConnectionError, ssl.SSLError) as e:
                # The link died without a clean close (reset, path failure). Bytes already received
                # are still data: treat it as end of stream so a cut-off message is stored and
                # flagged as truncated instead of being discarded with the connection.
                self.connection_resets += 1
                log.warning("connection from %s ended abnormally: %s", peer_ip, e)
                data = b""
            frames = framer.feed(data) if data else framer.eof()
            payloads: list[bytes] = []
            nbytes = 0
            for fr in frames:
                if fr.kind is FrameKind.MSG:
                    devid = extract_device_id(fr.data)
                    if devid is None:
                        self.no_devid += 1
                    if fr.truncated:
                        self.truncated_messages += 1
                    key, line = envelope.build(fr.data, faz_id, peer_ip, devid, truncated=fr.truncated)
                    payloads.append(envelope.pack(key, line))
                    nbytes += len(fr.data)
                else:
                    oversize = self._oversize_write(oversize, fr, faz_id, peer_ip)
                    if fr.kind is FrameKind.OVERSIZE_END:
                        oversize = None
            if payloads:
                await self.spool.append(payloads)  # durable before we read again
                n = len(payloads)
                now = time.time()
                self.events += n
                self.bytes += nbytes
                self.last_event_ts = now
                st["events"] += n
                st["bytes"] += nbytes
                st["last_event_ts"] = now
            if not data:
                return
            if self._stopping:
                # Shutting down mid-stream: store any buffered partial message (flagged
                # truncated) so bytes already read are never abandoned, then close.
                tail = [envelope.pack(*envelope.build(fr.data, faz_id, peer_ip, extract_device_id(fr.data),
                                                      truncated=True))
                        for fr in framer.eof() if fr.kind is FrameKind.MSG]
                if tail:
                    self.truncated_messages += len(tail)
                    await self.spool.append(tail)
                return

    def _oversize_write(self, fh, fr, faz_id: str, peer_ip: str):
        """Preserve a message larger than SOC_MAX_MESSAGE_BYTES verbatim in deadletter/ (fsync'd)."""
        if fh is None:
            self.oversize_messages += 1
            name = f"oversize-{int(time.time() * 1000)}-{envelope.new_event_id()}.bin"
            path = self.spool.dir / "deadletter" / name
            fh = open(path, "wb")
            meta = {"reason": "message exceeds SOC_MAX_MESSAGE_BYTES", "faz_id": faz_id, "peer_ip": peer_ip,
                    "ts": time.time(), "file": name, "limit": self.cfg.max_message_bytes}
            (self.spool.dir / "deadletter" / (name + ".json")).write_text(json.dumps(meta))
            log.error("oversize message from %s preserved in deadletter/%s", faz_id, name)
        fh.write(fr.data)
        if fr.kind is FrameKind.OVERSIZE_END:
            fh.flush()
            os.fsync(fh.fileno())
            fh.close()
        return fh

    # -- health ------------------------------------------------------------------
    async def _sample(self) -> None:
        while True:
            self._samples.append((time.monotonic(), self.events, self.bytes))
            await asyncio.sleep(1.0)

    def _rates(self, window: float = 10.0) -> tuple[float, float]:
        if len(self._samples) < 2:
            return 0.0, 0.0
        t1, e1, b1 = self._samples[-1]
        for t0, e0, b0 in self._samples:
            if t1 - t0 <= window:
                dt = t1 - t0
                return ((e1 - e0) / dt, (b1 - b0) / dt) if dt > 0 else (0.0, 0.0)
        return 0.0, 0.0

    def metrics(self) -> dict:
        eps, bps = self._rates()
        sp = self.spool.stats()
        return {
            "service": "collector-receiver",
            "version": __version__,
            "uptime_seconds": round(time.time() - self.started, 1),
            "received_events_total": self.events,
            "received_bytes_total": self.bytes,
            "received_events_per_sec": round(eps, 2),
            "received_bytes_per_sec": round(bps, 2),
            "last_event_received_ts": self.last_event_ts,
            "rejected_connections_total": self.rejected_connections,
            "oversize_messages_total": self.oversize_messages,
            "truncated_messages_total": self.truncated_messages,
            "connection_resets_total": self.connection_resets,
            "messages_without_devid_total": self.no_devid,
            "active_connections": len(self._conns),
            "faz_sources": self.faz,
            "spool": {
                **sp.as_dict(),
                "blocked": self.spool.blocked,
                "blocked_seconds_total": self.spool.blocked_seconds,
                "write_errors_total": self.spool.write_errors,
                "records_written_total": self.spool.records_written,
                "fsyncs_total": self.spool.fsyncs,
                "last_write_ts": self.spool.last_write_ts,
                "recovered_truncated_bytes": self.spool.recovered_truncated_bytes,
            },
        }

    def healthy(self) -> tuple[bool, str]:
        if self.spool.blocked:
            return False, "spool full: intake blocked"
        if self.spool.write_errors and (self.spool.last_write_ts or 0) < time.time() - 30:
            return False, "spool write errors"
        return True, "ok"

    async def _on_health(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
            path = line.split(b" ")[1].decode("ascii", "replace") if line.count(b" ") >= 2 else "/"
            if path.startswith("/metrics"):
                status, body = 200, self.metrics()
            elif path.startswith("/healthz"):
                ok, reason = self.healthy()
                status, body = (200 if ok else 503), {"status": reason, "spool_level": self.spool.stats().level}
            else:
                status, body = 404, {"error": "not found"}
            raw = json.dumps(body).encode()
            writer.write(b"HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                         % (status, b"OK" if status == 200 else b"ERR", len(raw)) + raw)
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()


async def _amain() -> None:
    logging.basicConfig(level=os.environ.get("SOC_LOG_LEVEL", "INFO"),
                        format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}')
    os.umask(0o007)  # spool files are shared with the other collector process via group soc-spool
    rx = Receiver(ReceiverConfig())
    await rx.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    log.info("shutdown requested")
    await rx.stop()


def main() -> None:
    asyncio.run(_amain())


if __name__ == "__main__":
    main()
