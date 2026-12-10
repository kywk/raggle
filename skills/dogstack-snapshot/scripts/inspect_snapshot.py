"""Validate a Dogstack snapshot and report coverage with resolved evidence."""

import argparse
import json
from pathlib import Path

from dogstack.snapshot import read_json, validate_snapshot


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    try:
        snapshot = read_json(args.snapshot)
        validate_snapshot(snapshot)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")

    evidence = {entry["id"]: entry for entry in snapshot["evidence"]}
    gaps = [
        {**gap, "evidence": [evidence[identifier] for identifier in gap["evidence_ids"]]}
        for gap in snapshot["coverage_gaps"]
    ]
    print(json.dumps({
        "service": snapshot["service"],
        "commit": snapshot["commit"],
        "entity_count": len(snapshot["entities"]),
        "relation_count": len(snapshot["relations"]),
        "coverage_gaps": gaps,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
