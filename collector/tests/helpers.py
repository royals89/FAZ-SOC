"""Shared test helpers. FakeKinesis is an in-memory stand-in for the PutRecords API."""
import asyncio
import json

from soc_collector import envelope
from soc_collector.config import PublisherConfig, ReceiverConfig, SpoolConfig, parse_faz_sources
from soc_collector.spool import SpoolWriter


def run(coro):
    return asyncio.run(coro)


def spool_cfg(path, **kw):
    kw.setdefault("min_free_bytes", 0)
    kw.setdefault("capacity_bytes", 1 << 30)
    return SpoolConfig(directory=str(path), **kw)


def rx_cfg(path, sources='{"faz-test": ["127.0.0.1/32"]}', **kw):
    spool = kw.pop("spool", None) or spool_cfg(path)
    return ReceiverConfig(listen_host="127.0.0.1", listen_port=0, faz_sources=parse_faz_sources(sources),
                          allow_plaintext=kw.pop("allow_plaintext", True), health_host="127.0.0.1",
                          health_port=0, spool=spool, **kw)


def pub_cfg(path, **kw):
    spool = kw.pop("spool", None) or spool_cfg(path)
    kw.setdefault("backoff_base", 0.0)
    kw.setdefault("idle_sleep", 0.01)
    return PublisherConfig(stream_name="test-stream", region="ap-south-1", spool=spool, **kw)


async def write_events(directory, raws, faz="faz-test", **kw):
    w = SpoolWriter(directory, min_free_bytes=0, capacity_bytes=kw.pop("capacity_bytes", 1 << 30), **kw)
    await w.start()
    from soc_collector.parser import extract_device_id
    payloads = [envelope.pack(*envelope.build(r, faz, "127.0.0.1", extract_device_id(r))) for r in raws]
    await w.append(payloads)
    await w.close()
    return w


class FakeKinesis:
    """Records every accepted record; `script` decides the outcome of each call.

    script items (consumed one per put_records call, then everything succeeds):
      "ok"                      all records accepted
      ("fail", [idx, ...])      those indexes fail with ProvisionedThroughputExceededException
      ("raise", Exception)      the whole call raises
      "short"                   response has fewer results than records
      "noseq"                   first record comes back without SequenceNumber or ErrorCode
    """

    def __init__(self, script=None):
        self.script = list(script or [])
        self.accepted = []   # (partition_key, data)
        self.calls = []      # number of records per call
        self._seq = 0

    def put_records(self, StreamName, Records):
        self.calls.append(len(Records))
        step = self.script.pop(0) if self.script else "ok"
        if isinstance(step, tuple) and step[0] == "raise":
            raise step[1]
        fail = set(step[1]) if isinstance(step, tuple) and step[0] == "fail" else set()
        out = []
        for i, r in enumerate(Records):
            if i in fail:
                out.append({"ErrorCode": "ProvisionedThroughputExceededException", "ErrorMessage": "Rate exceeded"})
            elif step == "noseq" and i == 0:
                out.append({})
            else:
                self._seq += 1
                self.accepted.append((r["PartitionKey"], r["Data"]))
                out.append({"SequenceNumber": str(self._seq), "ShardId": "shardId-000000000000"})
        if step == "short":
            # the service "accepted" them but we cannot tell which: undo, as a real ambiguous reply would force a resend
            out = out[:-1]
        return {"FailedRecordCount": len(fail), "Records": out}

    def envelopes(self):
        out = []
        for key, data in self.accepted:
            assert data.endswith(b"\n")
            for line in data[:-1].split(b"\n"):
                env = json.loads(line)
                env["_partition_key"] = key
                out.append(env)
        return out

    def raws(self):
        return [envelope.raw_bytes(e) for e in self.envelopes()]
