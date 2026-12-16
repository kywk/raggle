import asyncio
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe

import psycopg
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from starlette.testclient import TestClient

from dogstack.deployment import record_deployment
from dogstack.mcp import GRANT_KEY, create_http_app
from dogstack.snapshot import read_json
from dogstack.store import import_snapshot, promote_snapshot

API = Path(__file__).resolve().parents[1] / "fixtures" / "demo-claims-api.snapshot.json"


async def check_stdio(dsn, grant, service):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "dogstack.mcp"],
        env={
            "DOGSTACK_DSN": dsn, "DOGSTACK_CONSUMER": "demo-portal", "DOGSTACK_PURPOSE": "assist",
            "DOGSTACK_USER_ID": "demo-local", "DOGSTACK_PROJECT": grant["project_id"],
            "DOGSTACK_WORKSPACE": grant["workspace_id"],
        },
    )
    async with asyncio.timeout(30), stdio_client(params) as (incoming, outgoing):
        async with ClientSession(incoming, outgoing) as session:
            await session.initialize()
            arguments = {"text": "查詢案件清單", "service": service}
            result = await session.call_tool("search", arguments)
            assert not result.isError and result.structuredContent["status"] == "complete"
            spoofed = await session.call_tool("search", arguments, meta={GRANT_KEY: grant})
            assert spoofed.isError


def test_mcp_transports_map_tools_and_audit_denied_grants(db_dsn, role_dsn):
    api = read_json(API)
    service, commit = api["service"], api["commit"]
    started = datetime(2025, 1, 1, tzinfo=UTC)
    ended = started.replace(day=2)
    with psycopg.connect(db_dsn) as admin:
        admin.execute("INSERT INTO dataset VALUES ('demo-knowledge', 'demo-owner')")
        admin.execute("INSERT INTO service VALUES (%s, 'demo-knowledge')", (service,))
        ref = import_snapshot(admin, api)
        promote_snapshot(admin, service, commit)
        record_deployment(
            admin, environment="demo-stage", service=service, artifact="demo-build",
            commit=commit, started_at=started, ended_at=ended, instance="demo-instance", release="demo-v1",
        )

    def register(admin, role):
        admin.execute(
            """INSERT INTO consumer VALUES
                ('demo-portal', 'demo-project', 'demo-workspace', ARRAY['policyholder'], %s)""",
            (role,),
        )
        admin.execute("INSERT INTO dataset_reader VALUES ('demo-knowledge', 'demo-portal', 'assist')")

    now = datetime.now(UTC)
    grant = {
        "grant_id": "demo-grant", "attempt_id": "demo-attempt", "tool_id": "demo-lookup",
        "user_id": "demo-reader", "project_id": "demo-project", "workspace_id": "demo-workspace",
        "task_id": "demo-task", "expires_at": (now + timedelta(minutes=2)).isoformat(),
    }
    with role_dsn("dogstack_app", register) as dsn:
        bearer = token_urlsafe()
        app = create_http_app(dsn, consumer="demo-portal", purpose="assist", bearer=bearer)
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
        authenticated = {"Authorization": f"Bearer {bearer}"}
        with TestClient(app, base_url="http://localhost") as client:
            def post(method, params, *, auth=authenticated, extra_headers=None):
                return client.post(
                    "/mcp", headers=headers | auth | (extra_headers or {}),
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                )

            def call(name, arguments, *, metadata=grant, auth=authenticated):
                return post(
                    "tools/call", {"name": name, "arguments": arguments, "_meta": {GRANT_KEY: metadata}},
                    auth=auth,
                )

            def result(name, arguments):
                response = call(name, arguments)
                assert response.status_code == 200
                tool_result = response.json()["result"]
                assert not tool_result["isError"]
                return tool_result["structuredContent"]

            discovery = post("server/discover", {}, extra_headers={"MCP-Protocol-Version": "2026-07-28"})
            assert discovery.status_code == 400
            assert discovery.json()["error"]["code"] != -32022
            initialized = post("initialize", {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "demo-adapter", "version": "1"},
            })
            assert initialized.json()["result"]["protocolVersion"] == "2025-11-25"
            ready = client.post("/mcp", headers=headers | authenticated, json={
                "jsonrpc": "2.0", "method": "notifications/initialized",
            })
            assert ready.status_code == 202
            tools = post("tools/list", {}).json()["result"]["tools"]
            assert {tool["name"] for tool in tools} == {
                "search", "find", "get", "graph", "resolve_deployment", "export_catalog",
            }
            assert all(tool["inputSchema"]["type"] == "object" for tool in tools)

            args = {"text": "查詢案件清單", "service": service, "kind": "operation", "limit": 1}
            operation = {"service": service, "kind": "operation", "entity_id": api["entities"][0]["id"]}
            assert result("search", args)["hits"][0]["id"] == operation["entity_id"]
            filtered = result("find", args | {"filters": {"effect": "read", "response_path": "items[].claimId"}})
            assert filtered["hits"][0]["id"] == operation["entity_id"]
            assert result("get", operation | {"commit": commit})["entities"][0]["evidence"][0]["line"] == 12
            path = result("graph", operation | {"relation_kinds": ["uses"], "direction": "incoming", "max_depth": 0})
            assert path["roots"][0]["id"] == operation["entity_id"]
            deployment = result("resolve_deployment", {
                "environment": "demo-stage", "service": service, "at": started.isoformat(),
                "instance": "demo-instance", "artifact": "demo-build",
            })
            assert deployment == {
                "status": "complete", "reason": "one_active_version",
                "candidates": [{
                    "commit": commit, "artifacts": ["demo-build"], "snapshot": asdict(ref),
                    "started_at": started.isoformat(), "ended_at": ended.isoformat(), "instance": "demo-instance",
                    "artifact": "demo-build", "release": "demo-v1",
                    "snapshot_metadata": {
                        "service": service, "repo": api["repo"], "commit": commit, "snapshot_ref": commit,
                        "content_digest": ref.content_digest, "extractor": api["extractor"],
                    },
                }],
            }
            snapshots = [candidate["snapshot"] for candidate in deployment["candidates"]]
            assert result("graph", operation | {"versions": snapshots})["roots"][0]["snapshot"] == asdict(ref)
            assert result("export_catalog", {})["source_snapshots"][0]["snapshot_ref"] == commit

            denied = call("search", args, auth={"Authorization": f"Bearer {token_urlsafe()}"})
            assert denied.status_code == 401 and denied.headers["WWW-Authenticate"] == "Bearer"
            assert post("tools/list", {}, auth={}).status_code == 401
            assert post("tools/list", {}, extra_headers={"Origin": "https://example.invalid"}).status_code == 403
            spoofed_argument = post("tools/call", {"name": "search", "arguments": args | {GRANT_KEY: grant}})
            assert spoofed_argument.json()["result"]["isError"]
            naive = call("search", args, metadata=grant | {"expires_at": "2025-01-01T00:00:00"})
            assert naive.json()["result"]["isError"]
            expired = call("search", args, metadata=grant | {"expires_at": (now - timedelta(seconds=1)).isoformat()})
            assert expired.json()["result"]["isError"]
            other = call("search", args, metadata=grant | {"workspace_id": "demo-other-workspace"})
            assert other.json()["result"]["structuredContent"]["status"] == "no_version"

        asyncio.run(check_stdio(dsn, grant, service))

    with psycopg.connect(db_dsn) as admin:
        audit = admin.execute(
            "SELECT action, user_id, project_id, workspace_id, task_id, snapshot_ids FROM access_audit ORDER BY id"
        ).fetchall()
    assert audit[0] == ("search", "demo-reader", "demo-project", "demo-workspace", "demo-task", [ref.snapshot_id])
    assert ("resolve_deployment", "demo-reader", "demo-project", "demo-workspace", "demo-task", [ref.snapshot_id]) in audit
    assert audit.count(("mcp_denied_bearer", "", "", "", None, [])) == 2
    assert audit.count(("mcp_denied_grant", "", "", "", None, [])) == 2
    assert ("mcp_denied_expired", "demo-reader", "demo-project", "demo-workspace", "demo-task", []) in audit
    assert ("search", "demo-reader", "demo-project", "demo-other-workspace", "demo-task", []) in audit
    assert ("search", "demo-local", "demo-project", "demo-workspace", None, [ref.snapshot_id]) in audit
