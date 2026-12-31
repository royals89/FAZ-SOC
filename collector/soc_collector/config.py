"""Environment-based configuration. No secrets and no AWS keys are read from here:
AWS credentials come from the role session supplied to the publisher container.
"""

from __future__ import annotations

import ipaddress
import json
import os
from dataclasses import dataclass, field


def _env(name: str, default: str | None = None) -> str:
    v = os.environ.get(name, default)
    if v is None or v == "":
        raise SystemExit(f"missing required setting {name}")
    return v


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def parse_faz_sources(text: str) -> dict[str, list[ipaddress._BaseNetwork]]:
    """``{"faz-dc1": ["10.1.2.3/32"], ...}`` -> validated networks. Refuses any-source entries."""
    data = json.loads(text)
    if not isinstance(data, dict) or not data:
        raise ValueError("SOC_FAZ_SOURCES must be a non-empty JSON object")
    out: dict[str, list[ipaddress._BaseNetwork]] = {}
    for faz_id, cidrs in data.items():
        if isinstance(cidrs, str):
            cidrs = [cidrs]
        nets = [ipaddress.ip_network(c, strict=False) for c in cidrs]
        for n in nets:
            if n.prefixlen == 0:
                raise ValueError(f"{faz_id}: a 0-length prefix would accept any source")
        out[str(faz_id)] = nets
    return out


@dataclass
class SpoolConfig:
    directory: str = field(default_factory=lambda: os.environ.get("SOC_SPOOL_DIR", "/var/lib/soc/spool"))
    segment_max_bytes: int = field(default_factory=lambda: _int("SOC_SPOOL_SEGMENT_BYTES", 64 * 1024 * 1024))
    # 0 = derive from the filesystem size (95%).
    capacity_bytes: int = field(default_factory=lambda: _int("SOC_SPOOL_CAPACITY_BYTES", 0))
    hard_limit_ratio: float = field(default_factory=lambda: _float("SOC_SPOOL_HARD_LIMIT_RATIO", 0.95))
    min_free_bytes: int = field(default_factory=lambda: _int("SOC_SPOOL_MIN_FREE_BYTES", 1024**3))
    retain_published_bytes: int = field(default_factory=lambda: _int("SOC_SPOOL_RETAIN_PUBLISHED_BYTES", 0))


@dataclass
class ReceiverConfig:
    listen_host: str = field(default_factory=lambda: os.environ.get("SOC_LISTEN_HOST", "0.0.0.0"))  # nosec B104 - listener inside the container; exposure is set by the published port and security group
    listen_port: int = field(default_factory=lambda: int(_env("SOC_COLLECTOR_PORT")))
    faz_sources: dict = field(default_factory=lambda: parse_faz_sources(_env("SOC_FAZ_SOURCES")))
    framing: str = field(default_factory=lambda: os.environ.get("SOC_FRAMING", "auto"))
    max_message_bytes: int = field(default_factory=lambda: _int("SOC_MAX_MESSAGE_BYTES", 262_144))
    max_connections: int = field(default_factory=lambda: _int("SOC_MAX_CONNECTIONS", 64))
    read_chunk_bytes: int = field(default_factory=lambda: _int("SOC_READ_CHUNK_BYTES", 262_144))
    linger_ms: float = field(default_factory=lambda: _float("SOC_SPOOL_LINGER_MS", 2.0))
    # Kernel receive buffer per connection in bytes; 0 keeps the OS default.
    socket_rcvbuf: int = field(default_factory=lambda: _int("SOC_SOCKET_RCVBUF", 0))
    # TLS: set both to enable. Set SOC_TLS_CLIENT_CA to require client certificates (mTLS).
    tls_cert: str | None = field(default_factory=lambda: os.environ.get("SOC_TLS_CERT") or None)
    tls_key: str | None = field(default_factory=lambda: os.environ.get("SOC_TLS_KEY") or None)
    tls_client_ca: str | None = field(default_factory=lambda: os.environ.get("SOC_TLS_CLIENT_CA") or None)
    # Plain TCP must be chosen explicitly; Direct Connect is not encrypted by default.
    allow_plaintext: bool = field(default_factory=lambda: os.environ.get("SOC_ALLOW_PLAINTEXT", "false").lower() == "true")
    health_host: str = field(default_factory=lambda: os.environ.get("SOC_HEALTH_HOST", "127.0.0.1"))
    health_port: int = field(default_factory=lambda: _int("SOC_RECEIVER_HEALTH_PORT", 9101))
    spool: SpoolConfig = field(default_factory=SpoolConfig)


@dataclass
class PublisherConfig:
    stream_name: str = field(default_factory=lambda: _env("SOC_KINESIS_STREAM"))
    region: str = field(default_factory=lambda: os.environ.get("AWS_REGION", "ap-south-1"))
    endpoint_url: str | None = field(default_factory=lambda: os.environ.get("SOC_KINESIS_ENDPOINT_URL") or None)
    # Kinesis limits (docs/milestone-0/04 section 2). Defaults stay below the documented
    # 1 MiB record / 500 records / 5 MiB request limits; larger opt-in limits are not assumed.
    max_record_bytes: int = field(default_factory=lambda: _int("SOC_KINESIS_MAX_RECORD_BYTES", 256 * 1024))
    max_request_records: int = field(default_factory=lambda: _int("SOC_KINESIS_MAX_REQUEST_RECORDS", 500))
    max_request_bytes: int = field(default_factory=lambda: _int("SOC_KINESIS_MAX_REQUEST_BYTES", 4 * 1024 * 1024))
    window_bytes: int = field(default_factory=lambda: _int("SOC_PUBLISH_WINDOW_BYTES", 4 * 1024 * 1024))
    # Client-side rate limit; set to (shards x 1 MiB/s) or lower. 0 disables.
    rate_bytes_per_sec: int = field(default_factory=lambda: _int("SOC_PUBLISH_RATE_BYTES_PER_SEC", 0))
    rate_records_per_sec: int = field(default_factory=lambda: _int("SOC_PUBLISH_RATE_RECORDS_PER_SEC", 0))
    backoff_base: float = field(default_factory=lambda: _float("SOC_BACKOFF_BASE_SECONDS", 0.2))
    backoff_cap: float = field(default_factory=lambda: _float("SOC_BACKOFF_CAP_SECONDS", 30.0))
    idle_sleep: float = field(default_factory=lambda: _float("SOC_PUBLISH_IDLE_SECONDS", 0.2))
    health_host: str = field(default_factory=lambda: os.environ.get("SOC_HEALTH_HOST", "127.0.0.1"))
    health_port: int = field(default_factory=lambda: _int("SOC_PUBLISHER_HEALTH_PORT", 9102))
    cloudwatch_namespace: str | None = field(default_factory=lambda: os.environ.get("SOC_CLOUDWATCH_NAMESPACE") or None)
    cloudwatch_interval: float = field(default_factory=lambda: _float("SOC_CLOUDWATCH_INTERVAL_SECONDS", 60.0))
    spool: SpoolConfig = field(default_factory=SpoolConfig)
