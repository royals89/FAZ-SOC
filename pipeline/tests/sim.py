"""SIMULATED Firehose for offline tests. Not the AWS service.

Mirrors the two behaviours the design relies on:
  1. record payloads are concatenated unchanged into one object, then GZIP-compressed;
  2. objects are written under <prefix_root>year=/month=/day=/hour=/ using the arrival time in UTC.
Real Firehose buffering, retries, error-prefix output and naming are NOT reproduced.
"""
import gzip
import uuid
from datetime import datetime, timezone

PREFIX_ROOT = "raw/source=fortianalyzer/"


def key_for(arrival: datetime, prefix_root: str = PREFIX_ROOT) -> str:
    a = arrival.astimezone(timezone.utc)
    return f"{prefix_root}year={a:%Y}/month={a:%m}/day={a:%d}/hour={a:%H}/sim-{a:%Y-%m-%d-%H-%M-%S}-{uuid.uuid4()}.ndjson.gz"


def put_object(s3, bucket, payloads, arrival, prefix_root=PREFIX_ROOT):
    key = key_for(arrival, prefix_root)
    s3.put_object(Bucket=bucket, Key=key, Body=gzip.compress(b"".join(payloads)))
    return key


def drain_stream_to_s3(kinesis, stream, s3, bucket, arrival, records_per_object=50):
    """Read every record from every shard and deliver it the way Firehose would."""
    keys, batch = [], []
    for shard in kinesis.list_shards(StreamName=stream)["Shards"]:
        it = kinesis.get_shard_iterator(StreamName=stream, ShardId=shard["ShardId"],
                                        ShardIteratorType="TRIM_HORIZON")["ShardIterator"]
        while it:
            resp = kinesis.get_records(ShardIterator=it, Limit=1000)
            if not resp["Records"]:
                break
            for r in resp["Records"]:
                batch.append(r["Data"])
                if len(batch) >= records_per_object:
                    keys.append(put_object(s3, bucket, batch, arrival))
                    batch = []
            it = resp.get("NextShardIterator")
    if batch:
        keys.append(put_object(s3, bucket, batch, arrival))
    return keys
