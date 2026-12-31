"""Send SYNTHETIC TEST EVENTS to the collector and write a SHA-256 manifest.

For tracing known events through the pipeline. Every line is unique and is
clearly marked as a test event (devid SOCTEST..., msg "SOC PIPELINE SYNTHETIC
TEST EVENT"). These are NOT FortiAnalyzer logs.

    python -m soc_pipeline.testsend --host 10.x.x.x --port 6514 --count 1000 --manifest manifest.txt \
        [--tls --cafile ca.pem] [--rate 200]

The sending address must be registered with the collector (SOC_FAZ_SOURCES)
and allowed by the security group; otherwise the connection is refused.
"""

from __future__ import annotations

import argparse
import hashlib
import socket
import ssl
import sys
import time
import uuid


def make_lines(count: int, run_id: str, devices: int = 4) -> list[bytes]:
    return [
        (f'date=1970-01-01 time=00:00:00 devname="SOCTEST{i % devices:02d}" devid="SOCTEST{i % devices:012d}" '
         f'type="event" subtype="system" level="notice" logid="0000000000" '
         f'msg="SOC PIPELINE SYNTHETIC TEST EVENT" testrun="{run_id}" testseq={i}').encode()
        for i in range(count)
    ]


def send(host: str, port: int, lines: list[bytes], *, tls: bool = False, cafile: str | None = None,
         rate: float = 0.0, timeout: float = 30.0) -> None:
    sock = socket.create_connection((host, port), timeout=timeout)
    if tls:
        ctx = ssl.create_default_context(cafile=cafile)
        sock = ctx.wrap_socket(sock, server_hostname=host)
    try:
        t0 = time.monotonic()
        for i, line in enumerate(lines):
            sock.sendall(line + b"\n")
            if rate > 0:
                ahead = (i + 1) / rate - (time.monotonic() - t0)
                if ahead > 0:
                    time.sleep(ahead)
        sock.shutdown(socket.SHUT_WR)
        # Wait for the collector to close: it closes after storing what it read.
        sock.settimeout(timeout)
        while sock.recv(4096):
            pass
    finally:
        sock.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="soc_pipeline.testsend", description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--count", type=int, default=1000)
    ap.add_argument("--rate", type=float, default=200.0, help="events per second; 0 = unpaced")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--tls", action="store_true")
    ap.add_argument("--cafile")
    a = ap.parse_args(argv)
    run_id = uuid.uuid4().hex[:12]
    lines = make_lines(a.count, run_id)
    with open(a.manifest, "w") as f:
        f.write("".join(hashlib.sha256(l).hexdigest() + "\n" for l in lines))
    start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    send(a.host, a.port, lines, tls=a.tls, cafile=a.cafile, rate=a.rate)
    print(f"sent {len(lines)} synthetic test events, run {run_id}, started {start}; manifest: {a.manifest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
