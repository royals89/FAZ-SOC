"""How the queue worker reaches the agent.

AgentCoreInvoker   production: InvokeAgentRuntime on Amazon Bedrock AgentCore (boto3 'bedrock-agentcore').
HttpInvoker        development only: the same container run locally, POST /invocations.

STATUS: AgentCoreInvoker is exercised against a stub client that mirrors the boto3 operation's
parameters and response members. NOT TESTED against Amazon Bedrock AgentCore.
"""

from __future__ import annotations

import json

RETRYABLE_CODES = {"ThrottlingException", "InternalServerException", "ServiceQuotaExceededException",
                   "RetryableConflictException", "RuntimeClientError", "ServiceUnavailableException"}


class InvokeError(Exception):
    def __init__(self, message: str, *, retryable: bool, timed_out: bool = False) -> None:
        super().__init__(message)
        self.retryable, self.timed_out = retryable, timed_out


def _parse(raw: bytes) -> dict:
    try:
        out = json.loads(raw)
    except ValueError as e:
        raise InvokeError("the agent runtime returned a response that is not JSON", retryable=True) from e
    if not isinstance(out, dict):
        raise InvokeError("the agent runtime returned an unexpected response", retryable=True)
    if "error" in out and "status" not in out:
        raise InvokeError(f"the agent runtime refused the request: {str(out.get('error'))[:200]}", retryable=False)
    return out


class AgentCoreInvoker:
    def __init__(self, client, runtime_arn: str, qualifier: str | None = None) -> None:
        self.client, self.runtime_arn, self.qualifier = client, runtime_arn, qualifier

    def invoke(self, investigation_id: str, incident_id: str) -> dict:
        from botocore.exceptions import (BotoCoreError, ClientError, ConnectTimeoutError, EndpointConnectionError,
                                         ReadTimeoutError)
        kw = {"agentRuntimeArn": self.runtime_arn, "contentType": "application/json", "accept": "application/json",
              # One runtime session per investigation: nothing carries over between incidents.
              "runtimeSessionId": f"investigation-{investigation_id}",
              "payload": json.dumps({"investigation_id": investigation_id, "incident_id": incident_id}).encode()}
        if self.qualifier:
            kw["qualifier"] = self.qualifier
        try:
            resp = self.client.invoke_agent_runtime(**kw)
            body = resp["response"]
            raw = body.read() if hasattr(body, "read") else body
        except ReadTimeoutError as e:
            raise InvokeError("no answer from the agent runtime before the timeout", retryable=True, timed_out=True) from e
        except (ConnectTimeoutError, EndpointConnectionError) as e:
            raise InvokeError(f"agent runtime unreachable: {type(e).__name__}", retryable=True) from e
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "Unknown")
            raise InvokeError(f"InvokeAgentRuntime failed: {code}", retryable=code in RETRYABLE_CODES) from e
        except BotoCoreError as e:
            raise InvokeError(f"InvokeAgentRuntime failed: {type(e).__name__}", retryable=True) from e
        return _parse(raw if isinstance(raw, bytes) else str(raw).encode())


class HttpInvoker:
    def __init__(self, base_url: str, timeout: float, client=None) -> None:
        import httpx
        self.url = base_url.rstrip("/") + "/invocations"
        self.client = client or httpx.Client(timeout=httpx.Timeout(timeout, connect=5.0))

    def invoke(self, investigation_id: str, incident_id: str) -> dict:
        import httpx
        try:
            r = self.client.post(self.url, json={"investigation_id": investigation_id, "incident_id": incident_id})
        except httpx.TimeoutException as e:
            raise InvokeError("no answer from the agent runtime before the timeout", retryable=True, timed_out=True) from e
        except httpx.HTTPError as e:
            raise InvokeError(f"agent runtime unreachable: {type(e).__name__}", retryable=True) from e
        if r.status_code >= 500:
            raise InvokeError(f"agent runtime answered HTTP {r.status_code}", retryable=True)
        if r.status_code >= 400:
            raise InvokeError(f"agent runtime answered HTTP {r.status_code}", retryable=False)
        return _parse(r.content)
