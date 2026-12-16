"""MCP transports for the Dogstack client library."""

import argparse
import asyncio
import hmac
import logging
import os
import re
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any

import psycopg
import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from dogstack import catalog, deployment, graph as relations, read, search as retrieval
from dogstack.access import ReaderIdentity, record_read_audit

GRANT_KEY = "com.github.whippet.corgi/grant"
LOCAL_HOSTS = ("localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "[::1]", "[::1]:*")
log = logging.getLogger(__name__)


def _grant_reader(grant: object, reader: ReaderIdentity) -> ReaderIdentity:
    if not isinstance(grant, dict):
        raise ValueError("expected a Corgi grant object")
    fields = ("user_id", "project_id", "workspace_id", "task_id", "expires_at")
    for field in fields:
        value = grant.get(field)
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError(f"invalid Corgi grant field {field}")
        value.encode("utf-8")
    expires = datetime.fromisoformat(grant["expires_at"])
    if expires.utcoffset() is None:
        raise ValueError("Corgi grant expiry requires a timezone")
    return replace(
        reader, user_id=grant["user_id"], project=grant["project_id"],
        workspace=grant["workspace_id"], task_id=grant["task_id"], expires_at=expires,
    )


def _audit_denial(dsn: str, reader: ReaderIdentity, action: str) -> None:
    try:
        with psycopg.connect(dsn) as connection:
            record_read_audit(connection, reader, action)
    except psycopg.Error:
        log.error("Could not persist MCP access audit (%s)", action)


def _run_query(dsn, reader, query, arguments):
    try:
        with psycopg.connect(dsn) as connection:
            result = query(connection, reader, **arguments)
    except psycopg.Error:
        raise RuntimeError("Dogstack database operation failed") from None
    if isinstance(result, deployment.DeploymentResolution):
        return result.to_json_dict()
    return result if isinstance(result, dict) else asdict(result)


def _server(
    dsn: str, reader: ReaderIdentity, *, require_grant: bool, allowed_hosts: tuple[str, ...] = LOCAL_HOSTS,
) -> FastMCP:
    server = FastMCP(
        "Dogstack",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=list(allowed_hosts)),
    )
    readonly = ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
    )

    async def execute(ctx: Context, query, **arguments) -> dict[str, Any]:
        meta = ctx.request_context.meta
        metadata = (meta.model_extra or {}) if meta is not None else {}
        identity = reader
        if not require_grant and GRANT_KEY in metadata:
            await asyncio.to_thread(_audit_denial, dsn, reader, "mcp_denied_grant")
            raise PermissionError("Corgi grants require the authenticated HTTP transport")
        if require_grant:
            try:
                identity = _grant_reader(metadata.get(GRANT_KEY), reader)
            except ValueError:
                await asyncio.to_thread(_audit_denial, dsn, reader, "mcp_denied_grant")
                raise PermissionError("Corgi grant is missing or invalid") from None
            if identity.expires_at is not None and identity.expires_at <= datetime.now(UTC):
                await asyncio.to_thread(_audit_denial, dsn, identity, "mcp_denied_expired")
                raise PermissionError("Corgi grant has expired")
        return await asyncio.to_thread(_run_query, dsn, identity, query, arguments)

    @server.tool(annotations=readonly)
    async def search(
        ctx: Context, text: str, kind: str | None = None, service: str | None = None,
        commit: str | None = None, limit: int = 20, mode: str = "hybrid",
    ) -> dict[str, Any]:
        """Find visible entities by text. Omit commit to search current formal snapshots."""
        return await execute(
            ctx, retrieval.search, text=text, kind=kind, service=service, commit=commit, limit=limit, mode=mode,
        )

    @server.tool(annotations=readonly)
    async def find(
        ctx: Context, kind: str, filters: dict[str, str], text: str | None = None,
        service: str | None = None, commit: str | None = None, limit: int = 20,
    ) -> dict[str, Any]:
        """Filter visible entities. Operations allow method, effect, param_name, param_in, response_path."""
        return await execute(
            ctx, retrieval.find, kind=kind, filters=filters, text=text, service=service, commit=commit, limit=limit,
        )

    @server.tool(annotations=readonly)
    async def get(
        ctx: Context, service: str, kind: str, entity_id: str | None = None,
        commit: str | None = None, symbol: str | None = None,
    ) -> dict[str, Any]:
        """Fetch an entity and its evidence by ID, or by exact stack symbol for kind=symbol."""
        return await execute(
            ctx, read.get, service=service, kind=kind, entity_id=entity_id, commit=commit, symbol=symbol,
        )

    @server.tool(annotations=readonly)
    async def graph(
        ctx: Context, service: str, kind: str, entity_id: str, commit: str | None = None,
        relation_kinds: tuple[str, ...] | None = None, direction: relations.Direction = "outgoing",
        max_depth: int = 1, field_path: str | None = None,
        versions: dict[str, str | list[str]] | list[relations.SnapshotVersion | None] | None = None,
    ) -> dict[str, Any]:
        """Trace visible relations and evidence. Field paths start from an operation.

        Use versions instead of commit to select every service version, including the root.
        Pass a service-to-commit map (lists for concurrent versions) or deployment snapshot refs.
        """
        return await execute(
            ctx, relations.graph, service=service, kind=kind, entity_id=entity_id, commit=commit,
            relation_kinds=relation_kinds, direction=direction, max_depth=max_depth, field_path=field_path,
            versions=versions,
        )

    @server.tool(annotations=readonly)
    async def resolve_deployment(
        ctx: Context, environment: str, service: str, at: datetime,
        instance: str | None = None, artifact: str | None = None,
    ) -> dict[str, Any]:
        """Resolve versions at a timezone-aware timestamp with deployment and snapshot metadata."""
        return await execute(
            ctx, deployment.resolve_deployment, environment=environment, service=service, at=at,
            instance=instance, artifact=artifact,
        )

    @server.tool(annotations=readonly)
    async def export_catalog(ctx: Context) -> dict[str, Any]:
        """Build a catalog from the configured consumer's visible formal snapshots."""
        return await execute(ctx, catalog.export_catalog)

    return server


def create_http_app(
    dsn: str, *, consumer: str, purpose: str, bearer: str, allowed_hosts: tuple[str, ...] = LOCAL_HOSTS,
) -> Starlette:
    """Require the adapter's dedicated bearer token before accepting any MCP request."""
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", bearer):
        raise ValueError("configure a valid DOGSTACK_MCP_BEARER token")
    token = bearer.encode("ascii")
    unbound = ReaderIdentity(consumer=consumer, purpose=purpose, user_id="", project="", workspace="")
    app = _server(dsn, unbound, require_grant=True, allowed_hosts=allowed_hosts).streamable_http_app()

    async def authenticate(request, call_next):
        headers = request.headers.getlist("authorization")
        scheme, _, value = headers[0].partition(" ") if len(headers) == 1 else ("", "", "")
        if scheme.lower() != "bearer" or not hmac.compare_digest(value.encode("utf-8"), token):
            await asyncio.to_thread(_audit_denial, dsn, unbound, "mcp_denied_bearer")
            return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=authenticate)
    return app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="dogstack-mcp", description="Serve Dogstack read tools over MCP")
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--allow-host", action="append", help="Allow an additional HTTP Host value")
    args = parser.parse_args(argv)

    def required(name: str) -> str:
        value = os.environ.get(name, "")
        if not value.strip():
            parser.error(f"set {name}")
        return value

    dsn = required("DOGSTACK_DSN")
    consumer = required("DOGSTACK_CONSUMER")
    purpose = required("DOGSTACK_PURPOSE")
    if args.transport == "stdio":
        reader = ReaderIdentity(
            consumer=consumer, purpose=purpose, user_id=required("DOGSTACK_USER_ID"),
            project=required("DOGSTACK_PROJECT"), workspace=required("DOGSTACK_WORKSPACE"),
            task_id=os.environ.get("DOGSTACK_TASK_ID"),
        )
        _server(dsn, reader, require_grant=False).run("stdio")
    else:
        bearer = required("DOGSTACK_MCP_BEARER")
        try:
            app = create_http_app(
                dsn, consumer=consumer, purpose=purpose, bearer=bearer,
                allowed_hosts=(*LOCAL_HOSTS, *(args.allow_host or ())),
            )
        except ValueError as error:
            parser.error(str(error))
        uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
