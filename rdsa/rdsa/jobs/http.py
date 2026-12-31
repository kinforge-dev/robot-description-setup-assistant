"""The external runner contract over HTTPS, for a runner someone configured (#269).

One job is one request:

    POST <endpoint>
    Content-Type: application/zip              the artifact's files, nothing else
    RDSA-Job-Request: <base64url of the JobRequest JSON>

and the answer is a JobResponse as JSON (status 200), at most MAX_RESPONSE_BYTES. A cancel is
``DELETE <endpoint>/<job_id>``. The runner deletes the bundle when it has answered; RDSA keeps
only the report. docs/jobs.md has the rest of the contract.
"""
from __future__ import annotations

import base64
import threading
import urllib.request
from typing import Any

from .contract import MAX_RESPONSE_BYTES
from .runners import JobFailure


def post(endpoint: str, request_json: bytes, bundle: bytes, timeout_s: float,
         stop: threading.Event) -> bytes:
    if not endpoint.startswith("https://"):
        raise JobFailure("JOB_INPUT_REJECTED", "an external runner is reached over https only",
                         entity=endpoint)
    answer: dict[str, Any] = {}

    def send() -> None:
        request = urllib.request.Request(endpoint, data=bundle, method="POST", headers={
            "Content-Type": "application/zip",
            "RDSA-Job-Request": base64.urlsafe_b64encode(request_json).decode()})
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                answer["body"] = response.read(MAX_RESPONSE_BYTES + 1)
        except Exception as error:  # reported below
            answer["error"] = error

    worker = threading.Thread(target=send, daemon=True)
    worker.start()
    while worker.is_alive():
        if stop.wait(0.1):
            import json

            job_id = json.loads(request_json)["job_id"]
            try:
                urllib.request.urlopen(urllib.request.Request(
                    f"{endpoint.rstrip('/')}/{job_id}", method="DELETE"), timeout=10).close()
            except Exception:  # the job is dropped here either way
                pass
            raise JobFailure("JOB_CANCELLED", "the job was cancelled; the runner was told")
    if "error" in answer:
        error = answer["error"]
        if isinstance(error, TimeoutError):
            raise JobFailure("JOB_TIMEOUT", f"the runner did not answer in {timeout_s:g} s")
        raise JobFailure("JOB_INFRASTRUCTURE_ERROR", f"{type(error).__name__}: "
                         f"{str(error)[:300]}", entity=endpoint)
    body: bytes = answer.get("body", b"")
    if len(body) > MAX_RESPONSE_BYTES:
        raise JobFailure("JOB_EVIDENCE_TOO_LARGE", "the runner's answer is too large",
                         expected=MAX_RESPONSE_BYTES, unit="B")
    return body
