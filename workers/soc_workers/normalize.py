"""Envelope (as written by the collector) -> normalized event used by the indexer and the detection engine.

The original message is never changed; it stays in the envelope and in the S3 archive.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from soc_collector import parser

# An event timestamp is trusted only inside this band around the time the collector received it.
MAX_FUTURE_SKEW = 300.0
MAX_PAST_SKEW = 86_400.0


class BadEnvelope(ValueError):
    pass


def _epoch(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def decode_line(line: bytes) -> dict:
    try:
        env = json.loads(line)
    except (ValueError, UnicodeDecodeError) as e:
        raise BadEnvelope(f"not JSON: {e}") from e
    if not isinstance(env, dict) or not isinstance(env.get("event_id"), str) or not isinstance(env.get("recv_ts"), str):
        raise BadEnvelope("missing event_id or recv_ts")
    if "raw" not in env and "raw_b64" not in env:
        raise BadEnvelope("missing raw message")
    return env


def to_event(env: dict) -> dict[str, Any]:
    """Normalize one envelope. Pure function."""
    try:
        recv = _epoch(env["recv_ts"])
    except ValueError as e:
        raise BadEnvelope(f"bad recv_ts: {e}") from e
    if "raw" in env:
        ev = parser.normalize(env["raw"])
    else:
        # Not valid UTF-8 on receipt: kept verbatim in the archive, not parsed.
        ev = {"parse_ok": False}
    ev["event_id"] = env["event_id"]
    ev["recv_ts"] = env["recv_ts"]
    ev["faz_id"] = env.get("faz_id")
    if env.get("truncated"):
        ev["truncated"] = True
    if "device_id" not in ev and env.get("devid"):
        ev["device_id"] = env["devid"]

    ts, source = recv, "received"
    if ev.get("timestamp_source") in ("eventtime", "date_time_tz"):
        try:
            t = _epoch(ev["timestamp"])
            if recv - MAX_PAST_SKEW <= t <= recv + MAX_FUTURE_SKEW:
                ts, source = t, ev["timestamp_source"]
            else:
                source = "received_clock_skew"
        except ValueError:
            pass
    ev["ts"] = ts
    ev["ts_source"] = source

    # Derived fields used by rules. FortiOS log ID = 2-digit type + 2-digit subtype + 6-digit message ID.
    log_id = ev.get("log_id")
    if isinstance(log_id, str) and len(log_id) == 10 and log_id.isdigit():
        ev["message_id"] = int(log_id[4:])
    extra = ev.get("extra") or {}
    actor = (ev.get("vpn") or {}).get("remote_ip") or extra.get("remip") or ev.get("src_ip")
    if actor:
        ev["actor_ip"] = actor
    return ev


def summary(ev: dict) -> dict:
    """Small display summary stored with an incident's event reference (no raw log)."""
    out = {}
    for k in ("event_type", "event_subtype", "action", "src_ip", "dst_ip", "dst_port", "user", "log_id", "service"):
        if ev.get(k) is not None:
            out[k] = ev[k]
    threat = ev.get("threat") or {}
    for k in ("attack", "virus"):
        if threat.get(k):
            out[k] = threat[k]
    return out
