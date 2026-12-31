# 07 — S3 delivery failure

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Restore delivery from Kinesis through Firehose to the S3 raw archive. The archive is the 90-day system of record.

Design facts (from `infrastructure/terraform/modules/firehose` and `modules/s3`):

- Firehose reads the Kinesis stream and writes GZIP NDJSON objects (`.ndjson.gz`) under `raw/source=fortianalyzer/year=/month=/day=/hour=/` (UTC, arrival time).
- Records Firehose cannot deliver go under `errors/raw/<error type>/...` in the same bucket.
- Buffering: 128 MB or 300 seconds by default. An event can take the buffering interval to appear in S3.
- The bucket is encrypted with the `data` KMS key, versioned, denies non-TLS requests and denies object deletion.
- Firehose logs delivery errors to the log group `/aws/kinesisfirehose/<delivery-stream-name>`, log stream `S3Delivery`.

How real Firehose behaves (record concatenation, prefixes, error output) is UNVERIFIED in this project.

## How you find out

- The archive-freshness alarm (no new objects, or Firehose delivery age growing).
- The Firehose delivery-error alarm.
- Objects appear under the error prefix.
- `soc_pipeline.verify` exits with code 1.

Alarm names: `soc-prod-archive-delivery-failed`, `soc-prod-archive-delivery-delayed`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values.

## Impact

- Lost: nothing while the Kinesis stream still holds the records (default 168 hours). Whether Firehose resumes from where it stopped after a long failure is UNVERIFIED in this project.
- If delivery stays broken beyond the stream retention, those events never reach the archive. They would exist only in OpenSearch (7 days) and in FortiAnalyzer.
- Not affected: detection, alerts, search. They read the stream directly.
- Affected: Athena queries over the archive, and the AI tool that reads history from the archive.

## Diagnose

All AWS commands here are NOT TESTED against AWS.

Delivery stream state:

```bash
aws firehose describe-delivery-stream --delivery-stream-name <delivery-stream-name>
```

Delivery errors:

```bash
aws logs tail /aws/kinesisfirehose/<delivery-stream-name> --since 1h
```

Is the source stream healthy and is the publisher writing to it?

```bash
aws kinesis describe-stream-summary --stream-name <stream-name>
```

```bash
docker compose exec kinesis-publisher python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9102/metrics').read().decode())"
```

If the publisher is not delivering, the archive is empty because nothing enters the stream. Go to [01](01_Collector_Failure.md).

Newest objects for the current hour (UTC):

```bash
aws s3 ls s3://<raw-archive-bucket>/raw/source=fortianalyzer/year=<yyyy>/month=<mm>/day=<dd>/hour=<hh>/
```

Anything under the error prefix:

```bash
aws s3 ls s3://<raw-archive-bucket>/errors/raw/ --recursive
```

Full check of a time window. Run from a workstation with this repository and the `pipeline` package installed, using an identity that has `s3:ListBucket`, `s3:GetObject` on the bucket and `kms:Decrypt` on its key. No dedicated reader role exists in the Terraform yet; today only administrators can read the archive.

```bash
python -m soc_pipeline.verify --bucket <raw-archive-bucket> --start <start-utc-iso8601> --end <end-utc-iso8601> --json report.json
```

| Exit code | Meaning |
|---|---|
| 0 | No corrupt, malformed or error-prefix objects in the window |
| 1 | A problem was found; see `problems` in the report |
| 2 | Bad arguments |

The tool holds all event IDs of the window in memory. Use windows of hours, not a full day.

### Likely causes

| Sign in the Firehose log | Likely cause |
|---|---|
| Access denied on S3 | Bucket policy or the delivery role policy changed |
| KMS access denied or key disabled | The `data` key or its use through S3 or Kinesis changed |
| Cannot read the source stream | Stream deleted or re-created, or the role's read permission changed |
| No errors, no objects | Nothing is entering the stream, or a service event (runbook 03) |

## Fix

1. If nothing enters the stream: fix the collector side first ([01](01_Collector_Failure.md)).
2. If AWS reports a service event: wait ([03](03_AWS_Outage.md)). Do not change configuration.
3. If a permission, key or bucket policy was changed: compare with Terraform. Produce a plan and have it reviewed. The plan step is read-only against AWS:

```bash
make tf-plan
```

Applying the plan, or changing the role, key policy, bucket policy or delivery stream in any other way: **REQUIRES APPROVAL from the AWS account owner.**

4. If the delivery stream was deleted or must be re-created: it can be destroyed and re-created without touching archived data. **REQUIRES APPROVAL from the AWS account owner.** Where a new delivery stream starts reading the source stream is UNVERIFIED; expect a gap or duplicates and check with `soc_pipeline.verify`.
5. Objects under the error prefix are kept, not discarded. There is no tool in this repository that re-ingests them. Keep them and report the count and time range to `<platform engineer>`.

## Verify

1. Wait the buffering interval (default 300 seconds) plus one minute.
2. New objects exist for the current hour:

```bash
aws s3 ls s3://<raw-archive-bucket>/raw/source=fortianalyzer/year=<yyyy>/month=<mm>/day=<dd>/hour=<hh>/
```

3. No new objects under `errors/raw/`.
4. `soc_pipeline.verify` exits 0 for a window after the fix.
5. End-to-end trace with labelled synthetic test events, from a host whose address is registered with the collector. This sends test events into the production pipeline; agree it with `<on-call SOC lead>` first:

```bash
python -m soc_pipeline.testsend --host <collector-ip> --port <port> --count 1000 --manifest manifest.txt --tls --cafile ca.pem
```

```bash
python -m soc_pipeline.verify --bucket <raw-archive-bucket> --start <start-utc-iso8601> --end <end-utc-iso8601> --expected-sha256 manifest.txt --json report.json
```

6. Check the failure window for a gap with the Athena query in runbook 02 or 04.

## Rollback / if it does not work

- Reading and verifying change nothing.
- **Do not delete objects in the archive bucket**, including the error prefix. The bucket policy denies `s3:DeleteObject` and `s3:DeleteObjectVersion` for everyone unless a break-glass principal is listed in `archive_delete_allowed_principal_arns` (empty by default). Adding one is destructive in effect: **REQUIRES APPROVAL from the AWS account owner**, and deleted evidence cannot be restored after non-current versions expire (7 days).
- **Do not relax the bucket policy to "make Firehose work".** Fix the delivery role instead.
- If a Terraform change made delivery worse, apply the previous reviewed configuration. That is again an apply: **REQUIRES APPROVAL from the AWS account owner.**

## Escalate to

- `<platform engineer>` for any delivery error that is not a service event.
- `<AWS account owner>` for every change, and before the gap approaches the stream retention.
- `<on-call SOC lead>` if events were not archived, because the archive is the evidence record.
