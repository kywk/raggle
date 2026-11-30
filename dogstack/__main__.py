"""CLI entry point for snapshot export and validation."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from dogstack.snapshot import ContractError, build_snapshot, read_json, validate_snapshot


def _export(source, destination):
    try:
        snapshot = build_snapshot(read_json(source))
    except (ContractError, OSError) as error:
        print(f"{source}: {error}", file=sys.stderr)
        return 1

    try:
        temporary = NamedTemporaryFile(mode="w", dir=destination.parent, encoding="utf-8", delete=False)
        pending = Path(temporary.name)
        try:
            with temporary as stream:
                json.dump(snapshot, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
            pending.replace(destination)
        finally:
            pending.unlink(missing_ok=True)
    except (OSError, ValueError) as error:
        print(f"{destination}: {error}", file=sys.stderr)
        return 1
    print(f"{destination}: exported")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Export and validate Dogstack snapshots")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="build a snapshot from extractor JSON")
    export.add_argument("source", type=Path, help="extractor JSON file")
    export.add_argument("destination", type=Path, help="snapshot JSON file to write")
    validate = commands.add_parser("validate", help="verify one or more snapshots")
    validate.add_argument("snapshots", type=Path, nargs="+", help="snapshot JSON files")
    args = parser.parse_args()

    if args.command == "export":
        return _export(args.source, args.destination)

    status = 0
    for path in args.snapshots:
        try:
            validate_snapshot(read_json(path))
        except (ContractError, OSError) as error:
            print(f"{path}: {error}", file=sys.stderr)
            status = 1
        else:
            print(f"{path}: valid")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
