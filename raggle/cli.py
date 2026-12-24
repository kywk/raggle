"""Command-line adapter for the Raggle client library."""

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg import connect

from raggle.access import ReaderIdentity
from raggle.analyze import analyze
from raggle.catalog import export_catalog
from raggle.codegraph import codegraph
from raggle.deployment import resolve_deployment
from raggle.embeddings import FakeProvider, configured_provider, embed_snapshot
from raggle.graph import graph
from raggle.prune import prune_symbols
from raggle.read import get
from raggle.search import find, search
from raggle.settings import setting
from raggle.snapshot import read_json
from raggle.store import import_snapshot, promote_snapshot


def _timestamp(value: str) -> datetime:
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected an ISO 8601 timestamp with a timezone") from error
    if timestamp.utcoffset() is None:
        raise argparse.ArgumentTypeError("expected an ISO 8601 timestamp with a timezone")
    return timestamp


def _versions(value: str) -> dict | list:
    try:
        versions = json.loads(value)
    except json.JSONDecodeError as error:
        raise argparse.ArgumentTypeError("expected a JSON object or array") from error
    if not isinstance(versions, (dict, list)):
        raise argparse.ArgumentTypeError("expected a JSON object or array")
    return versions


def _reader_options() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    for flag in ("consumer", "purpose", "user-id", "project", "workspace"):
        name = flag.upper().replace("-", "_")
        default = setting(name) or None
        parser.add_argument(f"--{flag}", default=default, required=default is None, help=f"Defaults to RAGGLE_{name}")
    parser.add_argument("--task-id", default=setting("TASK_ID"), help="Defaults to RAGGLE_TASK_ID")
    parser.add_argument(
        "--expires-at", type=_timestamp, default=setting("EXPIRES_AT") or None,
        help="ISO 8601 with timezone. Defaults to RAGGLE_EXPIRES_AT",
    )
    return parser


def _reader(args: argparse.Namespace) -> ReaderIdentity:
    return ReaderIdentity(
        consumer=args.consumer, purpose=args.purpose, user_id=args.user_id,
        project=args.project, workspace=args.workspace, task_id=args.task_id, expires_at=args.expires_at,
    )


def _embed(connection, args):
    provider = FakeProvider() if args.fake else configured_provider(batch=True)
    if provider is None:
        raise ValueError("configure RAGGLE_EMBED_BASE_URL, MODEL and DIMENSIONS or use --fake")
    return embed_snapshot(connection, args.service, args.commit, provider, args.batch_size)


def _search(connection, args):
    return search(
        connection, _reader(args), text=args.text, kind=args.kind, service=args.service,
        commit=args.commit, limit=args.limit, mode=args.mode,
    )


def _find(connection, args):
    return find(
        connection, _reader(args), kind=args.kind, filters=args.filters, text=args.text,
        service=args.service, commit=args.commit, limit=args.limit,
    )


def _get(connection, args):
    return get(
        connection, _reader(args), service=args.service, kind=args.kind, entity_id=args.id,
        commit=args.commit, symbol=args.symbol,
    )


def _graph(connection, args):
    return graph(
        connection, _reader(args), service=args.service, kind=args.kind, entity_id=args.id,
        commit=args.commit, relation_kinds=args.relation_kind, direction=args.direction,
        max_depth=args.max_depth, field_path=args.field_path, versions=args.versions,
    )


def _resolve_deployment(connection, args):
    return resolve_deployment(
        connection, _reader(args), environment=args.environment, service=args.service, at=args.at,
        instance=args.instance, artifact=args.artifact,
    ).to_json_dict()


def _import_snapshot(connection, args):
    snapshot = import_snapshot(connection, read_json(args.snapshot))
    return {"status": "complete", "snapshot": snapshot}


def _promote_snapshot(connection, args):
    snapshot = promote_snapshot(connection, args.service, args.commit)
    return {"status": "complete" if snapshot is not None else "no_version", "snapshot": snapshot}


def _export_catalog(connection, args):
    return export_catalog(connection, _reader(args))


def _prune(connection, args):
    pruned = prune_symbols(connection, args.service, dry_run=args.dry_run)
    return {"status": "complete", "dry_run": args.dry_run, "snapshots": pruned}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="raggle", description="Query and publish Raggle knowledge")
    parser.add_argument("--dsn", default=setting("DSN"), help="Defaults to RAGGLE_DSN")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("analyze", help="Extract and validate a checkout without a database")
    command.add_argument("--root", type=Path, default=Path.cwd())
    command.add_argument("--commit", required=True)
    command.add_argument("--config", type=Path)
    command.add_argument("--service")
    command.add_argument("--repo")
    command.add_argument("--openapi", default="openapi.json")
    command.add_argument("--enrich", nargs="?", const="-", metavar="FILE",
                         help="Validate local AI proposals from FILE or stdin and update metadata.yaml")
    command.add_argument("--java-root", default="src/main/java")
    command.add_argument("--symbols", choices=("codegraph", "none"), default="codegraph",
                         help="Call graph provider. Without one the snapshot reports a coverage gap")
    reader = _reader_options()

    command = commands.add_parser("search", parents=[reader], help="Search visible entities")
    command.add_argument("text")
    command.add_argument("--kind")
    command.add_argument("--service")
    command.add_argument("--commit")
    command.add_argument("--limit", type=int, default=20)
    command.add_argument("--mode", choices=("hybrid", "semantic", "lexical"), default="hybrid")
    command.set_defaults(run=_search)

    command = commands.add_parser("find", parents=[reader], help="Filter visible entities by attributes")
    command.add_argument("--kind", required=True)
    command.add_argument("--filters", required=True, type=json.loads, help="JSON object of allowed attributes")
    command.add_argument("--text")
    command.add_argument("--service")
    command.add_argument("--commit")
    command.add_argument("--limit", type=int, default=20)
    command.set_defaults(run=_find)

    command = commands.add_parser("get", parents=[reader], help="Look up an entity with its evidence")
    command.add_argument("--service", required=True)
    command.add_argument("--kind", required=True)
    command.add_argument("--commit")
    selector = command.add_mutually_exclusive_group(required=True)
    selector.add_argument("--id")
    selector.add_argument("--symbol", help="Exact stack symbol for --kind symbol")
    command.set_defaults(run=_get)

    command = commands.add_parser("graph", parents=[reader], help="Traverse visible relations")
    command.add_argument("--service", required=True)
    command.add_argument("--kind", required=True)
    command.add_argument("--id", required=True)
    version = command.add_mutually_exclusive_group()
    version.add_argument("--commit")
    version.add_argument("--versions", type=_versions, help="JSON service-to-commit map or array of snapshot refs")
    command.add_argument("--relation-kind", action="append", help="Repeat to select multiple relation kinds")
    command.add_argument("--direction", choices=("incoming", "outgoing", "both"), default="outgoing")
    command.add_argument("--max-depth", type=int, default=1)
    command.add_argument("--field-path")
    command.set_defaults(run=_graph)

    command = commands.add_parser("resolve-deployment", parents=[reader], help="Resolve active snapshot versions")
    command.add_argument("--environment", required=True)
    command.add_argument("--service", required=True)
    command.add_argument("--at", required=True, type=_timestamp, help="ISO 8601 with timezone")
    command.add_argument("--instance")
    command.add_argument("--artifact")
    command.set_defaults(run=_resolve_deployment)

    command = commands.add_parser("embed", help="Embed one imported snapshot as its service CI role")
    command.add_argument("--service", required=True)
    command.add_argument("--commit", required=True)
    command.add_argument("--batch-size", type=int, default=64)
    command.add_argument("--fake", action="store_true", help="Use deterministic test vectors")
    command.set_defaults(run=_embed)

    command = commands.add_parser("import", help="Import a preview snapshot as its service CI role")
    command.add_argument("snapshot", type=Path)
    command.set_defaults(run=_import_snapshot)

    command = commands.add_parser("promote", help="Release a preview snapshot as its service CI role")
    command.add_argument("--service", required=True)
    command.add_argument("--commit", required=True)
    command.set_defaults(run=_promote_snapshot)

    command = commands.add_parser("prune", help="Clear symbols of superseded releases as the database owner")
    command.add_argument("--service", help="Defaults to every service")
    command.add_argument("--dry-run", action="store_true", help="Report what would be cleared")
    command.set_defaults(run=_prune)

    command = commands.add_parser("export-catalog", parents=[reader], help="Export the consumer's catalog bundle")
    command.set_defaults(run=_export_catalog)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "analyze" and not args.dsn:
        parser.error("set RAGGLE_DSN or provide --dsn")

    try:
        if args.command == "analyze":
            proposals = None
            if args.enrich is not None:
                proposals = json.load(sys.stdin) if args.enrich == "-" else read_json(Path(args.enrich))
                if not isinstance(proposals, dict):
                    raise ValueError("expected a metadata object")
            result = analyze(
                proposals=proposals, root=args.root, commit=args.commit, config=args.config,
                service=args.service, repo=args.repo, openapi=args.openapi, java_root=args.java_root,
                symbols=codegraph if args.symbols == "codegraph" else None,
            )
            covered = all(gap["kind"] != "symbols_unavailable" for gap in result["coverage_gaps"])
            print(json.dumps({"coverage_gaps": result["coverage_gaps"], "symbol_coverage": covered},
                             ensure_ascii=False), file=sys.stderr)
        else:
            with connect(args.dsn) as connection:
                result = args.run(connection, args)
    except psycopg.errors.InsufficientPrivilege:
        error = {"error": "permission_denied", "message": "database role lacks permission"}
    except psycopg.Error as exception:
        error = {"error": "database_error", "message": "database operation failed", "sqlstate": exception.sqlstate}
    except (OSError, ValueError) as exception:
        error = {"error": "invalid_input", "message": str(exception)}
    else:
        print(json.dumps(result, default=asdict, ensure_ascii=False))
        return 0
    print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
    return 1
