"""Corgi HTTP v1 consumer operations for a trusted product backend."""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException, HTTPResponse
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from dogstack.knowledge import ReaderScope


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_TASK_STATES = {"queued", "running", "waiting_input", "cancelling", "succeeded", "failed", "cancelled"}


class CorgiError(RuntimeError):
    """An HTTP rejection with the machine-readable v1 error code."""

    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        super().__init__(f"Corgi HTTP {status}: {code}")


class CorgiUnavailable(RuntimeError):
    """The response was unavailable. A submission may already have been accepted."""


class CorgiProtocolError(RuntimeError):
    """The response did not match the operation's v1 contract."""


@dataclass(frozen=True)
class TaskView:
    task_id: str
    status: str
    result_ref: str | None
    reason_code: str | None

    def usable_result_ref(
        self, *, source_revision: str, current_revision: str, authorize: Callable[[], bool]
    ) -> str | None:
        """Check the revision and live host policy before dereferencing a success.

        A host applying the result must also compare the revision in its write
        transaction.
        """
        if self.status != "succeeded" or not self.result_ref or source_revision != current_revision:
            return None
        return self.result_ref if authorize() is True else None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"invalid {field}")
    return value


def task_idempotency_key(
    scope: ReaderScope, *, source_id: str, source_revision: str, operation_id: str
) -> str:
    """Derive a stable Project-wide key for a product operation on one source revision."""
    fields = (
        scope.tenant_id, scope.project_id, scope.workspace_id, scope.user_id,
        source_id, source_revision, operation_id,
    )
    if any(not isinstance(value, str) or not value for value in fields):
        raise ValueError("source revision, operation and reader scope are required")
    encoded = json.dumps(fields, separators=(",", ":")).encode("ascii")
    return "dogstack-" + hashlib.sha256(encoded).hexdigest()


class CorgiConsumer:
    """A consumer credential bound to one Project in trusted deployment config."""

    def __init__(
        self, base_url: str, *, project_id: str, project_key: str,
        timeout: float = 10.0, opener: Callable[..., HTTPResponse] | None = None,
    ):
        url = urlsplit(base_url)
        loopback = url.hostname in {"127.0.0.1", "::1", "localhost"}
        if (
            not url.hostname or url.username is not None or url.query or url.fragment
            or (url.scheme != "https" and not (url.scheme == "http" and loopback))
        ):
            raise ValueError("Corgi base URL must use HTTPS or loopback HTTP")
        if not re.fullmatch(r"[!-~]+", project_key) or not timeout > 0:
            raise ValueError("Corgi requires a Project key and positive timeout")
        self._project_id = _identifier(project_id, "project_id")
        self._project_key = project_key
        self._base_url = base_url.rstrip("/") + "/v1"
        self._timeout = timeout
        self._open = opener if opener is not None else build_opener(_NoRedirect()).open

    def _request(
        self, scope: ReaderScope, method: str, path: str, status: int, body: dict | None = None
    ) -> dict:
        if scope.project_id != self._project_id:
            raise ValueError("reader scope does not match the Corgi Project")
        headers = {
            "Authorization": f"Bearer {self._project_key}",
            "X-Gateway-User-ID": _identifier(scope.user_id, "user_id"),
            "Accept": "application/json",
        }
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(payload) > 1024 * 1024:
                raise ValueError("Corgi JSON body exceeds 1 MiB")
            headers["Content-Type"] = "application/json"
        request = Request(self._base_url + path, data=payload, headers=headers, method=method)
        try:
            try:
                response = self._open(request, timeout=self._timeout)
            except HTTPError as error:
                response = error
            with response:
                actual_status, raw = response.status, response.read()
        except (OSError, HTTPException):
            raise CorgiUnavailable("Corgi response unavailable") from None

        try:
            document = json.loads(raw)
        except (ValueError, RecursionError):
            document = None
        if actual_status != status:
            error = document.get("error") if isinstance(document, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            if not isinstance(code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,127}", code):
                code = "unexpected_response"
            raise CorgiError(actual_status, code)
        if not isinstance(document, dict):
            raise CorgiProtocolError("expected a Corgi JSON object")
        return document

    def agents(self, scope: ReaderScope) -> tuple[tuple[str, str], ...]:
        query = urlencode({"workspace_id": _identifier(scope.workspace_id, "workspace_id")})
        data = self._request(scope, "GET", f"/agents?{query}", 200)
        agents = data.get("agents")
        if not isinstance(agents, list) or any(
            not isinstance(agent, dict) or not isinstance(agent.get("id"), str)
            or not _IDENTIFIER.fullmatch(agent["id"]) or not isinstance(agent.get("name"), str)
            for agent in agents
        ):
            raise CorgiProtocolError("invalid Corgi agents list")
        return tuple((agent["id"], agent["name"]) for agent in agents)

    def submit(
        self, scope: ReaderScope, *, agent_id: str, input: object, idempotency_key: str
    ) -> str:
        data = self._request(scope, "POST", "/tasks", 202, {
            "workspace_id": _identifier(scope.workspace_id, "workspace_id"),
            "agent_id": _identifier(agent_id, "agent_id"),
            "input": input,
            "idempotency_key": _identifier(idempotency_key, "idempotency_key"),
        })
        try:
            return _identifier(data.get("task_id"), "task_id")
        except ValueError:
            raise CorgiProtocolError("invalid Corgi task ID") from None

    def task(self, scope: ReaderScope, task_id: str) -> TaskView:
        path = "/tasks/" + quote(_identifier(task_id, "task_id"), safe="")
        data = self._request(scope, "GET", path, 200)
        if (data.get("task_id"), data.get("project_id"), data.get("workspace_id"), data.get("user_id")) != (
            task_id, scope.project_id, scope.workspace_id, scope.user_id,
        ):
            raise CorgiProtocolError("task identity does not match the request scope")
        status = data.get("status")
        result_ref = data.get("result_ref")
        reason = data.get("reason_code")
        if (
            not isinstance(status, str) or status not in _TASK_STATES
            or (result_ref is not None and not isinstance(result_ref, str))
            or (reason is not None and not isinstance(reason, str))
        ):
            raise CorgiProtocolError("invalid Corgi task status or result metadata")
        return TaskView(task_id, status, result_ref if status == "succeeded" else None, reason)
