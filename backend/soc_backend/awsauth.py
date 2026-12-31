"""AWS session for the backend container.

Same mechanism as the collector publisher: on the shared host a host-side
broker writes short-lived role credentials to a file mounted read-only into
this container (SOC_AWS_CREDENTIALS_FILE). Without it the default botocore
credential chain is used.
"""

from __future__ import annotations

import json
import os


def _read(path: str) -> dict:
    with open(path) as f:
        d = json.load(f)
    return {"access_key": d["AccessKeyId"], "secret_key": d["SecretAccessKey"],
            "token": d["SessionToken"], "expiry_time": d["Expiration"]}


def session(credentials_file: str | None = None):
    import boto3
    import botocore.session
    from botocore.credentials import RefreshableCredentials

    path = credentials_file or os.environ.get("SOC_AWS_CREDENTIALS_FILE")
    if not path:
        return boto3.Session()
    bs = botocore.session.get_session()
    bs._credentials = RefreshableCredentials.create_from_metadata(
        metadata=_read(path), refresh_using=lambda: _read(path), method="soc-credential-file")
    return boto3.Session(botocore_session=bs)
