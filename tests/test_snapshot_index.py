import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier

from dogstack.deployments import Deployment, ResolutionStatus
from dogstack.index import (
    OperationIdentity,
    QueryAccess,
    QueryStatus,
    SnapshotConflictError,
    SnapshotIndex,
    SnapshotSelector,
)
from dogstack.snapshot import ContractError, build_snapshot


OLD_COMMIT = "a" * 40
NEW_COMMIT = "b" * 40
UPSTREAM = OperationIdentity(
    "catalog", "http", version="v1", method="GET", route="/items/{id}"
)
FIELD_PATH = ("items", None, "sku")
ACCESS = QueryAccess("analyst", "field-impact", lambda reader, purpose, version: True)


def consumer_snapshot(service, commit=OLD_COMMIT, *, lines=(18,)):
    upstream_id = f"{service}/upstream"
    return build_snapshot({
        "schema_version": 1,
        "service": service,
        "repo": f"synthetic/{service}",
        "commit": commit,
        "extractor": {"name": "synthetic", "version": "1"},
        "config_digest": "sha256:" + "0" * 64,
        "operations": [
            {
                "id": "sync",
                "provider": service,
                "protocol": "job",
                "name": "sync",
                "inputs": [],
                "outputs": [],
            },
            {
                "id": upstream_id,
                "provider": "catalog",
                "protocol": "http",
                "version": "v1",
                "method": "GET",
                "route": "/items/{id}",
                "inputs": [],
                "outputs": [list(FIELD_PATH), ["items", None, "name"]],
            },
        ],
        "relations": [
            {
                "kind": "read",
                "source": {"operation": "sync"},
                "target": {
                    "operation": upstream_id,
                    "direction": "output",
                    "path": list(FIELD_PATH),
                },
                "evidence": {
                    "file": f"{service}/sync.py",
                    "line": line,
                    "symbol": "sync_items",
                    "method": "ast",
                    "aliases": [{"path": list(FIELD_PATH), "alias": ["item_code"]}],
                },
            }
            for line in lines
        ],
        "coverage_gaps": [],
    })


class SnapshotIndexTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "snapshots.sqlite3"

    def test_reopens_two_consumers_and_finds_each_use_of_the_same_field(self):
        warehouse_snapshot = consumer_snapshot("warehouse")
        del warehouse_snapshot["content_digest"]
        warehouse_snapshot["relations"].append({
            "kind": "call",
            "source": {"operation": "sync"},
            "target": {"operation": "warehouse/upstream"},
            "evidence": {"file": "warehouse/sync.py", "line": 14, "method": "ast"},
        })
        warehouse_version = SnapshotSelector("warehouse", commit=OLD_COMMIT)
        with SnapshotIndex(self.database) as index:
            index.import_snapshot("warehouse/build/1", build_snapshot(warehouse_snapshot))
            index.import_snapshot("frontdesk/build/1", consumer_snapshot("frontdesk", lines=(7, 24)))

        with SnapshotIndex(self.database) as index:
            warehouse, frontdesk = index.query(
                (warehouse_version, SnapshotSelector("frontdesk", commit=OLD_COMMIT)),
                access=ACCESS,
                operation=UPSTREAM,
                direction="output",
                path=FIELD_PATH,
            )
            operation_level, = index.query((warehouse_version,), access=ACCESS, operation=UPSTREAM)
            other_field, = index.query(
                (warehouse_version,),
                access=ACCESS,
                operation=UPSTREAM,
                direction="output",
                path=("items", None, "name"),
            )
            other_route, = index.query(
                (warehouse_version,), access=ACCESS, operation=replace(UPSTREAM, route="/items")
            )

        self.assertEqual(
            [
                (r.status, r.snapshots[0].service, r.snapshots[0].repo, r.snapshots[0].commit)
                for r in (warehouse, frontdesk)
            ],
            [
                (QueryStatus.COMPLETE, "warehouse", "synthetic/warehouse", OLD_COMMIT),
                (QueryStatus.COMPLETE, "frontdesk", "synthetic/frontdesk", OLD_COMMIT),
            ],
        )
        self.assertEqual(
            [
                (m.relation["evidence"]["file"], m.relation["evidence"]["line"])
                for r in (warehouse, frontdesk)
                for m in r.matches
            ],
            [("warehouse/sync.py", 18), ("frontdesk/sync.py", 7), ("frontdesk/sync.py", 24)],
        )
        evidence = warehouse.matches[0].relation["evidence"]
        self.assertEqual(evidence["symbol"], "sync_items")
        self.assertEqual(evidence["aliases"][0]["alias"], ["item_code"])
        self.assertEqual(warehouse.snapshots[0].extractor_version, "1")
        self.assertEqual(warehouse.matches[0].source_operation["provider"], "warehouse")
        self.assertEqual(warehouse.matches[0].relation["target"]["operation"], "warehouse/upstream")
        self.assertEqual([match.relation["kind"] for match in operation_level.matches], ["read", "call"])
        self.assertIs(other_field.status, QueryStatus.NO_DEPENDENCY)
        self.assertIs(other_route.status, QueryStatus.NO_DEPENDENCY)

    def test_failed_import_leaves_previous_version_readable_and_can_be_retried(self):
        selectors = (
            SnapshotSelector("warehouse", commit=OLD_COMMIT),
            SnapshotSelector("warehouse", commit=NEW_COMMIT),
        )
        newer = consumer_snapshot("warehouse", NEW_COMMIT, lines=(23, 29))
        with (
            SnapshotIndex(self.database) as writer,
            SnapshotIndex(self.database) as reader,
            closing(sqlite3.connect(self.database)) as fault,
        ):
            writer.import_snapshot("warehouse/build/1", consumer_snapshot("warehouse"))
            fault.execute("""
                CREATE TRIGGER interrupted_import
                BEFORE INSERT ON snapshot_relations WHEN NEW.ordinal = 1
                BEGIN SELECT RAISE(ABORT, 'interrupted import'); END
            """)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "interrupted import"):
                writer.import_snapshot("warehouse/build/2", newer)

            old, failed = reader.query(selectors, access=ACCESS, operation=UPSTREAM)
            self.assertEqual(old.matches[0].relation["evidence"]["line"], 18)
            self.assertIs(failed.status, QueryStatus.NO_VERSION)
            self.assertEqual(failed.snapshots, ())

            fault.execute("DROP TRIGGER interrupted_import")
            writer.import_snapshot("warehouse/build/2", newer)
            old, retried = reader.query(selectors, access=ACCESS, operation=UPSTREAM)
            self.assertEqual(old.matches[0].relation["evidence"]["line"], 18)
            self.assertEqual([m.relation["evidence"]["line"] for m in retried.matches], [23, 29])

    def test_retries_keep_one_publication_and_conflicts_leave_it_unchanged(self):
        ref = "warehouse/build/1"
        snapshot = consumer_snapshot("warehouse")
        with SnapshotIndex(self.database) as index:
            original = index.import_snapshot(ref, snapshot)
            self.assertEqual(index.import_snapshot(ref, snapshot), original)
            with self.assertRaises(SnapshotConflictError):
                index.import_snapshot(ref, consumer_snapshot("warehouse", lines=(22,)))
            with self.assertRaises(SnapshotConflictError):
                index.import_snapshot(ref, snapshot, preview=True)

            result, = index.query(
                (SnapshotSelector("warehouse", snapshot_ref=ref),), access=ACCESS, operation=UPSTREAM
            )
        self.assertEqual(result.snapshots, (original,))
        self.assertEqual([m.relation["evidence"]["line"] for m in result.matches], [18])

    def test_concurrent_imports_for_one_reference_keep_one_complete_publication(self):
        ref = "warehouse/build/1"
        start = Barrier(4, timeout=10)

        def publish(line):
            snapshot = consumer_snapshot("warehouse", lines=(line, line + 1))
            start.wait()
            with SnapshotIndex(self.database) as index:
                try:
                    index.import_snapshot(ref, snapshot)
                except SnapshotConflictError:
                    return None
                return line

        with ThreadPoolExecutor(max_workers=4) as workers:
            winners = [line for line in workers.map(publish, (10, 20, 30, 40)) if line is not None]

        self.assertEqual(len(winners), 1)
        with SnapshotIndex(self.database) as index:
            result, = index.query(
                (SnapshotSelector("warehouse", snapshot_ref=ref),), access=ACCESS, operation=UPSTREAM
            )
        self.assertEqual(
            [match.relation["evidence"]["line"] for match in result.matches],
            [winners[0], winners[0] + 1],
        )

    def test_new_complete_snapshot_removes_a_dependency_while_old_version_replays(self):
        selectors = (
            SnapshotSelector("warehouse", commit=OLD_COMMIT),
            SnapshotSelector("warehouse", commit=NEW_COMMIT),
            SnapshotSelector("warehouse", commit="c" * 40),
        )
        with SnapshotIndex(self.database) as index:
            first = index.import_snapshot("warehouse/build/1", consumer_snapshot("warehouse"))
            latest = index.import_snapshot(
                "warehouse/build/2", consumer_snapshot("warehouse", NEW_COMMIT, lines=())
            )
            unsupported = {**consumer_snapshot("warehouse"), "schema_version": 2}
            with self.assertRaisesRegex(ContractError, "unsupported snapshot schema version"):
                index.import_snapshot("warehouse/build/3", unsupported)
            tampered = {**consumer_snapshot("warehouse"), "commit": "c" * 40}
            with self.assertRaisesRegex(ContractError, "SHA-256 does not match"):
                index.import_snapshot("warehouse/build/3", tampered)

            old, new, missing = index.query(selectors, access=ACCESS, operation=UPSTREAM)

        self.assertEqual(old.snapshots, (first,))
        self.assertTrue(old.matches)
        self.assertEqual(new.snapshots, (latest,))
        self.assertIs(new.status, QueryStatus.NO_DEPENDENCY)
        self.assertEqual(new.matches, ())
        self.assertIs(missing.status, QueryStatus.NO_VERSION)

    def test_authorization_hides_denied_repos_and_ignores_them_for_version_selection(self):
        allowed_ref, restricted_ref = "warehouse/visible", "warehouse/internal"
        restricted = consumer_snapshot("warehouse", lines=(99,))
        del restricted["content_digest"]
        restricted["repo"] = "synthetic/internal"
        restricted["coverage_gaps"].append({
            "kind": "dynamic_route",
            "reason": "internal runtime route",
            "evidence": {"file": "internal/route.py", "line": 91, "method": "ast"},
        })

        def authorize(reader, purpose, snapshot):
            return (reader, purpose, snapshot.repo) == (
                "analyst", "field-impact", "synthetic/warehouse"
            )

        selectors = (
            SnapshotSelector("warehouse", commit=OLD_COMMIT),
            SnapshotSelector("warehouse", snapshot_ref=restricted_ref),
            SnapshotSelector("warehouse", snapshot_ref="never-published"),
        )
        with SnapshotIndex(self.database) as index:
            visible = index.import_snapshot(allowed_ref, consumer_snapshot("warehouse"))
            internal = index.import_snapshot(restricted_ref, build_snapshot(restricted))
            looked_up, denied, missing = index.query(
                selectors,
                access=QueryAccess("analyst", "field-impact", authorize),
                operation=UPSTREAM,
            )
            both_visible, = index.query(
                selectors[:1], access=ACCESS, operation=UPSTREAM
            )
            denied_purpose, = index.query(
                selectors[:1], access=QueryAccess("analyst", "other-purpose", authorize)
            )

        self.assertEqual(looked_up.snapshots, (visible,))
        self.assertIs(looked_up.status, QueryStatus.COMPLETE)
        self.assertEqual(looked_up.coverage_gaps, ())
        self.assertEqual([m.relation["evidence"]["line"] for m in looked_up.matches], [18])
        self.assertEqual(denied, missing)
        self.assertEqual(denied_purpose, missing)
        self.assertEqual(missing.snapshots, ())
        self.assertIs(missing.status, QueryStatus.NO_VERSION)
        self.assertIs(both_visible.status, QueryStatus.AMBIGUOUS_VERSION)
        self.assertEqual(both_visible.snapshots, (internal, visible))

    def test_preview_is_available_by_reference_with_catalog_and_coverage_gap(self):
        ref = "warehouse/pr/42"
        preview = consumer_snapshot("warehouse", lines=())
        del preview["content_digest"]
        preview["coverage_gaps"].append({
            "kind": "dynamic_route",
            "reason": "resolved at runtime",
            "scope": {"operation": "sync"},
            "evidence": {"file": "warehouse/router.py", "symbol": "dispatch", "method": "ast"},
        })
        exact_ref = SnapshotSelector("warehouse", snapshot_ref=ref)

        with SnapshotIndex(self.database) as index:
            version = index.import_snapshot(ref, build_snapshot(preview), preview=True)
            regular, catalog = index.query(
                (SnapshotSelector("warehouse", commit=OLD_COMMIT), exact_ref), access=ACCESS
            )
            coverage, = index.query((exact_ref,), access=ACCESS, operation=UPSTREAM)

        self.assertIs(regular.status, QueryStatus.NO_VERSION)
        self.assertEqual(catalog.snapshots, (version,))
        self.assertIs(catalog.status, QueryStatus.PARTIAL_COVERAGE)
        self.assertEqual([operation["id"] for operation in catalog.operations], ["sync"])
        self.assertIs(coverage.status, QueryStatus.PARTIAL_COVERAGE)
        self.assertEqual(coverage.matches, ())
        self.assertEqual(coverage.coverage_gaps[0]["evidence"]["symbol"], "dispatch")

    def test_deployment_resolution_follows_late_import_rollout_and_rollback(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        canary = start + timedelta(minutes=10)
        cutover = start + timedelta(minutes=20)
        rollback_at = start + timedelta(minutes=30)
        old = Deployment(
            "production", "warehouse", "initial", "artifact-1", start, cutover,
            snapshot_ref="warehouse/build/1",
        )
        new = Deployment(
            "production", "warehouse", "rollout", "artifact-2", canary, rollback_at,
            snapshot_ref="warehouse/build/2",
        )
        rollback = replace(old, release_id="rollback", effective_from=rollback_at, effective_until=None)
        history = (old, new, rollback)

        with SnapshotIndex(self.database) as index:
            def at(instant, **filters):
                return index.resolve_deployment(
                    history, environment="production", service="warehouse", at=instant,
                    access=ACCESS, **filters,
                )

            self.assertIs(at(cutover).status, ResolutionStatus.PENDING_SNAPSHOT)
            index.import_snapshot(new.snapshot_ref, consumer_snapshot("warehouse", NEW_COMMIT))
            overlapping = at(canary)
            self.assertIs(overlapping.status, ResolutionStatus.AMBIGUOUS)
            self.assertEqual(
                {c.deployment.artifact_id: c.snapshot_ready for c in overlapping.candidates},
                {"artifact-1": False, "artifact-2": True},
            )

            index.import_snapshot(old.snapshot_ref, consumer_snapshot("warehouse"))
            current = at(cutover)
            self.assertIs(current.status, ResolutionStatus.RESOLVED)
            self.assertEqual(current.candidates[0].deployment, new)
            self.assertEqual(at(canary, artifact_id="artifact-1").candidates[0].deployment, old)
            rolled_back = at(rollback_at)
            self.assertIs(rolled_back.status, ResolutionStatus.RESOLVED)
            chosen = rolled_back.candidates[0].deployment
            evidence, = index.query(
                (SnapshotSelector(chosen.service, snapshot_ref=chosen.snapshot_ref),),
                access=ACCESS,
                operation=UPSTREAM,
            )
        self.assertEqual(chosen, rollback)
        self.assertEqual(evidence.snapshots[0].commit, OLD_COMMIT)

    def test_deployment_readiness_requires_a_readable_released_snapshot_for_its_service(self):
        instant = datetime(2026, 1, 1, tzinfo=timezone.utc)
        deployment = Deployment(
            "production", "warehouse", "release", "artifact", instant, snapshot_ref="regular"
        )
        denied = QueryAccess("analyst", "incident", lambda reader, purpose, snapshot: False)
        with SnapshotIndex(self.database) as index:
            index.import_snapshot("regular", consumer_snapshot("warehouse"))
            index.import_snapshot("preview", consumer_snapshot("warehouse"), preview=True)
            index.import_snapshot("different-service", consumer_snapshot("frontdesk"))
            for ref, access in (
                ("regular", denied),
                ("preview", ACCESS),
                ("different-service", ACCESS),
                ("missing", ACCESS),
            ):
                with self.subTest(ref=ref):
                    result = index.resolve_deployment(
                        (replace(deployment, snapshot_ref=ref),),
                        environment="production",
                        service="warehouse",
                        at=instant,
                        access=access,
                    )
                    self.assertIs(result.status, ResolutionStatus.PENDING_SNAPSHOT)
                    self.assertFalse(result.candidates[0].snapshot_ready)
