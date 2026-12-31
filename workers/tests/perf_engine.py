"""Throughput of decode + normalize + all rules on SYNTHETIC events, one process, no I/O.
    python tests/perf_engine.py [events]
A planning number for this machine only; not a production capacity claim."""
import dataclasses
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in ("workers", "collector", "workers/tests"):
    sys.path.insert(0, str(ROOT / p))

from helpers import deny, ips, line, vpn_fail  # noqa: E402
from soc_workers.detection.engine import Engine  # noqa: E402
from soc_workers.detection.rules import load_rules  # noqa: E402
from soc_workers.normalize import decode_line, to_event  # noqa: E402

n = int(sys.argv[1]) if len(sys.argv) > 1 else 200_000
lines = []
for i in range(n):
    t = i * 0.001
    if i % 50 == 0:
        lines.append(line(deny(src=f"203.0.{i % 200}.{i % 250 + 1}", dst=f"10.1.{i % 30}.{i % 200 + 1}", port=1 + i % 60000), at=t))
    elif i % 997 == 0:
        lines.append(line(vpn_fail(ip=f"198.51.100.{i % 250 + 1}"), at=t))
    elif i % 4999 == 0:
        lines.append(line(ips(src=f"203.0.113.{i % 250 + 1}"), at=t))
    else:
        lines.append(line(f'date=2027-01-15 time=08:00:00 logid="0000000013" type="traffic" subtype="forward" level="notice" '
                          f'devid="FGTESTSN{i % 40:08d}" vd="root" srcip=10.{i % 200}.{i % 250}.{i % 250 + 1} srcport={1024 + i % 60000} '
                          f'srcintf="port1" dstip=198.51.{i % 100}.{i % 250 + 1} dstport=443 dstintf="wan1" policyid=12 sessionid={i} '
                          f'proto=6 action="close" service="HTTPS" duration=12 sentbyte={i % 90000} rcvdbyte={i % 500000} app="HTTPS.BROWSER"', at=t))
size = sum(len(x) for x in lines)
engine = Engine([dataclasses.replace(r, enabled=True) for r in load_rules(ROOT / "detection-rules")])
t0 = time.perf_counter()
found = 0
for ln in lines:
    found += len(engine.process(to_event(decode_line(ln))))
dt = time.perf_counter() - t0
print(f"events={n} seconds={dt:.2f} events_per_second={n / dt:,.0f} envelope_MB_per_second={size / dt / 1e6:.1f} "
      f"detections={found} tracked_keys={engine.tracked_keys()} avg_envelope_bytes={size // n}")
