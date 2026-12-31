"""AWS session for the publisher container.

On the shared host the instance metadata hop limit is 1, so containers cannot
read the instance role. A host-side broker assumes the per-function role and
writes short-lived credentials to a JSON file mounted read-only into the
container (deployment/host/soc-credential-broker.sh). This module makes
botocore re-read that file before the credentials expire.

Without SOC_AWS_CREDENTIALS_FILE the default botocore credential chain is used
(for example on a dedicated host with its own instance role, or in tests).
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
