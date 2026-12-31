"""Event envelope: the unit stored in the spool, sent to Kinesis and archived in S3.

One envelope is one line of NDJSON:

    {"v":1,"event_id":"...","recv_ts":"...","faz_id":"...","peer_ip":"...",
     "devid":"...","raw_sha256":"...","raw":"<exact received message>"}

``raw`` is the message exactly as received (framing delimiter excluded). When
the bytes are not valid UTF-8, or contain characters JSON cannot round-trip,
``raw_b64`` is used instead so the original bytes are always recoverable.
``raw_sha256`` is always the hash of the original bytes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from datetime import datetime, timezone

VERSION = 1
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_MAX_KEY = 255


def new_event_id(now_ms: int | None = None) -> str:
    """ULID: 48-bit millisecond timestamp + 80 random bits, 26 Crockford base32 chars.

    Assigned once at receipt and stored in the spool, so publish retries and
    replays carry the same ID (consumers deduplicate on it).
    """
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    value = (ms << 80) | int.from_bytes(os.urandom(10), "big")
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def build(raw: bytes, faz_id: str, peer_ip: str, devid: str | None, *, truncated: bool = False,
          now: float | None = None) -> tuple[str, bytes]:
    """Return (partition_key, envelope_line). The line has no trailing newline."""
    ts = time.time() if now is None else now
    env: dict[str, object] = {
        "v": VERSION,
        "event_id": new_event_id(int(ts * 1000)),
        "recv_ts": datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "faz_id": faz_id,
        "peer_ip": peer_ip,
    }
    if devid:
        env["devid"] = devid
    if truncated:
        env["truncated"] = True
    env["raw_sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8")
        # Lone surrogates cannot occur after a strict decode; NUL and other
        # control characters are escaped by json.dumps and round-trip exactly.
        env["raw"] = text
    except UnicodeDecodeError:
        env["raw_b64"] = base64.b64encode(raw).decode("ascii")
    line = json.dumps(env, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return (devid or faz_id), line


def raw_bytes(envelope: dict) -> bytes:
    """Recover the original message bytes from a decoded envelope."""
    if "raw_b64" in envelope:
        return base64.b64decode(envelope["raw_b64"])
    return envelope["raw"].encode("utf-8")


def pack(key: str, line: bytes) -> bytes:
    """Spool payload: 1-byte key length + key + envelope line."""
    k = key.encode("utf-8")[:_MAX_KEY]
    return bytes([len(k)]) + k + line


def unpack(payload: bytes) -> tuple[str, bytes]:
    n = payload[0]
    return payload[1 : 1 + n].decode("utf-8", "replace"), payload[1 + n :]
