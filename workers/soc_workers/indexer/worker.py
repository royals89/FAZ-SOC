"""OpenSearch indexer: Kinesis -> normalize -> bulk index into daily indices.

    python -m soc_workers.indexer.worker

Documents use the collector's event ID as _id, so replays overwrite instead of duplicating.
"""

from __future__ import annotations

import json
import logging
import threading
import time

from soc_backend import logging_setup
from soc_backend.awsauth import session as aws_session
from soc_backend.config import DatabaseSettings
from soc_backend.db import make_engine, make_session_factory
from soc_backend.opensearch import OpenSearchClient, OpenSearchError

from .. import runtime
from ..normalize import BadEnvelope, decode_line, to_event
from ..stream import Batch, Checkpoints, StreamConsumer
from .mapping import TEMPLATE_NAME, index_name, to_doc

log = logging.getLogger("soc.indexer")
CONSUMER = "indexer"
RETRY_ITEM_STATUS = (429, 502, 503, 504)


class TemplateMissing(RuntimeError):
    pass


class Indexer:
    def __init__(self, client: OpenSearchClient, dead_letters: runtime.DeadLetters, *, store_raw: bool = True,
                 max_bulk_bytes: int = 5_000_000, max_bulk_docs: int = 2000, item_retries: int = 4,
                 sleep=time.sleep) -> None:
        self.client, self.dead, self.store_raw = client, dead_letters, store_raw
        self.max_bulk_bytes, self.max_bulk_docs, self.item_retries, self._sleep = max_bulk_bytes, max_bulk_docs, item_retries, sleep
        self.stats = {"events": 0, "indexed": 0, "bad_envelopes": 0, "rejected": 0, "item_retries": 0, "bulk_requests": 0,
                      "bulk_bytes": 0}

    def check_template(self) -> None:
        """Refuse to index without the template: dynamic mappings would create a wrong, expensive index."""
        try:
            self.client.request("GET", f"/_index_template/{TEMPLATE_NAME}")
        except OpenSearchError as e:
            if e.status == 404:
                raise TemplateMissing(f"index template '{TEMPLATE_NAME}' is missing; run soc_workers.indexer.setup") from e
            raise

    def handle(self, batch: Batch) -> None:
        actions, bad = [], []
        for seq, line in batch.lines:
            try:
                env = decode_line(line)
                ev = to_event(env)
            except BadEnvelope as e:
                self.stats["bad_envelopes"] += 1
                bad.append({"shard_id": batch.shard_id, "sequence_number": seq, "reason": "bad_envelope", "error": str(e)})
                continue
            self.stats["events"] += 1
            doc = to_doc(ev, env.get("raw") if self.store_raw else None)
            head = json.dumps({"index": {"_index": index_name(ev["ts"]), "_id": ev["event_id"]}}, separators=(",", ":"))
            actions.append((ev["event_id"], seq, (head + "\n" + json.dumps(doc, separators=(",", ":")) + "\n").encode()))
        chunk, size = [], 0
        for a in actions:
            if chunk and (size + len(a[2]) > self.max_bulk_bytes or len(chunk) >= self.max_bulk_docs):
                bad += self._bulk(batch.shard_id, chunk)
                chunk, size = [], 0
            chunk.append(a)
            size += len(a[2])
        if chunk:
            bad += self._bulk(batch.shard_id, chunk)
        self.dead.write(bad)

    def _bulk(self, shard_id: str, actions: list) -> list[dict]:
        """Index one chunk. Returns permanently rejected documents; raises if the cluster cannot take the rest."""
        rejected, pending = [], actions
        for attempt in range(self.item_retries + 1):
            body = b"".join(a[2] for a in pending)
            resp = self.client.request("POST", "/_bulk", body=body, ndjson=True)      # raises on request failure
            self.stats["bulk_requests"] += 1
            self.stats["bulk_bytes"] += len(body)
            items = resp.get("items", [])
            if len(items) != len(pending):
                raise OpenSearchError(f"bulk response has {len(items)} items for {len(pending)} documents")
            retry = []
            for a, item in zip(pending, items):
                res = item.get("index", {})
                status = res.get("status", 0)
                if 200 <= status < 300:
                    self.stats["indexed"] += 1
                elif status in RETRY_ITEM_STATUS:
                    retry.append(a)
                else:
                    self.stats["rejected"] += 1
                    err = res.get("error", {})
                    rejected.append({"shard_id": shard_id, "sequence_number": a[1], "event_id": a[0],
                                     "reason": "index_rejected", "error": f"HTTP {status} {err.get('type')}: {err.get('reason')}"})
            if not retry:
                return rejected
            pending = retry
            self.stats["item_retries"] += len(retry)
            if attempt < self.item_retries:
                self._sleep(min(30.0, 0.5 * 2 ** attempt))
        # Still overloaded: fail the batch so the consumer re-reads it. Indexing is idempotent.
        raise OpenSearchError(f"{len(pending)} documents still rejected as overloaded after {self.item_retries} retries", 429)


def main() -> None:
    env = runtime.env
    logging_setup.configure(env("SOC_LOG_LEVEL", "INFO"))
    stream = runtime.require_env("SOC_KINESIS_STREAM")
    region = runtime.require_env("AWS_REGION")
    endpoint = runtime.require_env("SOC_OPENSEARCH_ENDPOINT")
    auth = env("SOC_OPENSEARCH_AUTH", "sigv4")

    factory = make_session_factory(make_engine(DatabaseSettings.from_env()))
    aws = aws_session()
    client = OpenSearchClient(endpoint, auth=auth, region=region, aws_session=aws, timeout=30.0,
                              allow_insecure=auth == "none")
    indexer = Indexer(client, runtime.DeadLetters(factory, CONSUMER),
                      store_raw=env("SOC_INDEX_STORE_RAW", "true").lower() in ("1", "true", "yes"))
    indexer.check_template()
    kinesis = aws.client("kinesis", region_name=region, endpoint_url=env("SOC_KINESIS_ENDPOINT_URL"))
    consumer = StreamConsumer(kinesis, stream, Checkpoints(factory, CONSUMER, stream), indexer.handle,
                              initial_position=env("SOC_STREAM_INITIAL_POSITION", "TRIM_HORIZON"),
                              batch_limit=int(env("SOC_INDEXER_BATCH_RECORDS", "200")))
    stop = threading.Event()

    def metrics() -> dict:
        return {**indexer.stats, **consumer.stats, "lag_ms": consumer.lag_ms(), "dead_letters": indexer.dead.total}

    def healthy() -> tuple[bool, str]:
        if consumer.failing_shards():
            return False, "stream reads or indexing are failing"
        if time.monotonic() - consumer.last_success > 300:
            return False, "no successful stream read for 5 minutes"
        return True, "ok"

    runtime.serve_health(metrics, healthy, env("SOC_HEALTH_HOST", "127.0.0.1"), int(env("SOC_HEALTH_PORT", "9104")))
    if env("SOC_CLOUDWATCH_NAMESPACE"):
        cw = aws.client("cloudwatch", region_name=region, endpoint_url=env("AWS_ENDPOINT_URL_CLOUDWATCH"))
        counters = {"events", "indexed", "bad_envelopes", "rejected", "item_retries", "bulk_requests", "handler_failures",
                    "read_throttled", "dead_letters"}
        threading.Thread(target=runtime.cloudwatch_loop, name="metrics", daemon=True,
                         args=(stop, cw, env("SOC_CLOUDWATCH_NAMESPACE"), metrics, counters, {"lag_ms"})).start()

    def shutdown() -> None:
        consumer.stopping = True
        stop.set()

    runtime.install_signals(shutdown)
    log.info("indexer starting: stream=%s endpoint=%s", stream, client.endpoint)
    consumer.run_forever()
    log.info("indexer stopped")


if __name__ == "__main__":
    main()
