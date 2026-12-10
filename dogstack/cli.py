"""Dogstack command-line entry point."""

import argparse
import json
import os
from collections.abc import Sequence

from psycopg import connect

from dogstack.access import ReaderIdentity
from dogstack.catalog import export_catalog


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dogstack")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export-catalog", help="Export the consumer's catalog bundle")
    export.add_argument("--dsn", default=os.environ.get("DOGSTACK_DSN"), help="PostgreSQL DSN")
    export.add_argument("--consumer", required=True)
    export.add_argument("--purpose", required=True)
    export.add_argument("--user-id", required=True)
    export.add_argument("--project", required=True)
    export.add_argument("--workspace", required=True)
    export.add_argument("--task-id")
    args = parser.parse_args(argv)
    if not args.dsn:
        export.error("configure DOGSTACK_DSN or pass --dsn")

    reader = ReaderIdentity(
        consumer=args.consumer,
        purpose=args.purpose,
        user_id=args.user_id,
        project=args.project,
        workspace=args.workspace,
        task_id=args.task_id,
    )
    with connect(args.dsn) as connection:
        print(json.dumps(export_catalog(connection, reader), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
