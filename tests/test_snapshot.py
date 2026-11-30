import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dogstack.snapshot import ContractError, read_json, validate_snapshot

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


class SnapshotTest(unittest.TestCase):
    def test_two_consumers_match_the_expected_field_evidence(self):
        expected = read_json(FIXTURES / "email-usage.expected.json")
        query = expected["query"]
        identity_fields = ("provider", "protocol", "version", "method", "route", "name")
        matches, gaps = [], []
        for service in ("orders", "support"):
            snapshot = read_json(FIXTURES / f"{service}.snapshot.json")
            validate_snapshot(snapshot)
            origin = {field: snapshot[field] for field in ("service", "repo", "commit")}
            identities = {
                op["id"]: {field: op[field] for field in identity_fields if field in op}
                for op in snapshot["operations"]
            }
            for relation in snapshot["relations"]:
                target = relation["target"]
                if {**target, "operation": identities[target["operation"]]} == query:
                    matches.append({**origin, "kind": relation["kind"], "evidence": relation["evidence"]})
            gaps.extend({**origin, **gap} for gap in snapshot["coverage_gaps"])

        self.assertEqual(expected["matches"], matches)
        self.assertEqual(expected["coverage_gaps"], gaps)

    def test_invalid_snapshots_report_the_location(self):
        snapshot = read_json(FIXTURES / "orders.snapshot.json")
        for path, replacement in (
            (("schema_version",), 2),
            (("content_digest",), "sha256:" + "0" * 64),
            (("relations", 0, "evidence"), {"file": "src/orders/create.py", "method": "ast"}),
            (("relations", 0, "target", "operation"), "missing"),
            (("relations", 1, "target", "path"), ["profile", "unknown"]),
        ):
            with self.subTest(path=path):
                invalid = copy.deepcopy(snapshot)
                parent = invalid
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = replacement
                with self.assertRaises(ContractError) as error:
                    validate_snapshot(invalid)
                self.assertEqual("/" + "/".join(map(str, path)), error.exception.pointer)

    def test_cli_exports_validates_and_preserves_prior_output_on_failure(self):
        expected = read_json(FIXTURES / "orders.snapshot.json")
        payload = {key: value for key, value in reversed(expected.items()) if key != "content_digest"}
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "extractor.json"
            destination = Path(directory) / "snapshot.json"
            source.write_text(json.dumps(payload), encoding="utf-8")
            exported = self.run_cli("export", source, destination)
            self.assertEqual(0, exported.returncode, exported.stderr)
            self.assertEqual(expected, read_json(destination))
            validated = self.run_cli("validate", destination, FIXTURES / "support.snapshot.json")
            self.assertEqual(0, validated.returncode, validated.stderr)

            original = destination.read_bytes()
            source.write_text(json.dumps({**payload, "schema_version": 2}), encoding="utf-8")
            invalid = self.run_cli("validate", source, destination)
            self.assertEqual(1, invalid.returncode)
            self.assertIn(f"{source}: /schema_version:", invalid.stderr)
            refused = self.run_cli("export", source, destination)
            self.assertEqual(1, refused.returncode)
            self.assertIn(f"{source}: /schema_version:", refused.stderr)
            self.assertEqual(original, destination.read_bytes())

    @staticmethod
    def run_cli(*arguments):
        return subprocess.run(
            [sys.executable, "-m", "dogstack", *map(str, arguments)],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
