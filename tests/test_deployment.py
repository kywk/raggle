from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from dogstack.access import ReaderIdentity
from dogstack.deployment import DeploymentConflict, end_deployment, record_deployment, resolve_deployment
from dogstack.snapshot import read_json
from dogstack.store import import_snapshot, promote_snapshot

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "demo-claims-api.snapshot.json"


def test_rollout_rollback_and_pending_release(db_dsn, role_connection):
    snapshot = read_json(FIXTURE)
    service = snapshot["service"]
    first_commit = snapshot["commit"]
    second_commit = "f" * 40
    t1, t2, t3, t4 = (datetime(2025, 1, day, tzinfo=UTC) for day in range(1, 5))
    scope = {"service": service, "environment": "demo-stage"}
    identity = ReaderIdentity("demo-detector", "diagnose", "demo-reader", "demo-project", "demo-workspace")
    with psycopg.connect(db_dsn) as admin:
        admin.execute("INSERT INTO dataset VALUES ('demo-api', 'demo-owner')")
        admin.execute("INSERT INTO service (id, dataset_id) VALUES (%s, 'demo-api')", (service,))

    def register(admin, role):
        admin.execute(
            """INSERT INTO consumer (id, project_id, workspace_id, audiences, db_role)
               VALUES ('demo-detector', 'demo-project', 'demo-workspace', ARRAY['staff'], %s)""",
            (role,),
        )
        admin.execute("INSERT INTO dataset_reader VALUES ('demo-api', 'demo-detector', 'diagnose')")

    with role_connection("dogstack_app", register) as reader, psycopg.connect(db_dsn, autocommit=True) as connection:
        first = import_snapshot(connection, snapshot)
        promote_snapshot(connection, service, first_commit)
        stable = record_deployment(
            connection, **scope, artifact="stable", commit=first_commit, instance="one", started_at=t1,
            release="demo-v1",
        )
        record_deployment(
            connection, **scope, artifact="mirror", commit=first_commit, started_at=t1.replace(hour=1), ended_at=t2,
        )
        rollout = record_deployment(
            connection, **scope, artifact="candidate", commit=second_commit, instance="two", started_at=t2,
        )
        assert record_deployment(
            connection, **scope, artifact="candidate", commit=second_commit, instance="two", started_at=t2,
        ) == rollout
        stable_write = dict(**scope, artifact="stable", commit=first_commit, instance="one", started_at=t1)
        assert record_deployment(connection, **stable_write, release="demo-v1") == stable
        with pytest.raises(DeploymentConflict, match="release label"):
            record_deployment(connection, **stable_write, release="demo-other")

        early = resolve_deployment(reader, identity, **scope, at=t1)
        assert early.status == "complete"
        assert len(early.candidates) == 1
        candidate = early.candidates[0]
        assert candidate.snapshot == first
        assert (candidate.started_at, candidate.ended_at, candidate.instance, candidate.artifact, candidate.release) == (
            t1, None, "one", "stable", "demo-v1",
        )
        assert asdict(candidate.snapshot_metadata) == {
            "service": service, "repo": snapshot["repo"], "commit": first_commit, "snapshot_ref": first_commit,
            "content_digest": first.content_digest, "extractor": snapshot["extractor"],
        }
        parallel = resolve_deployment(reader, identity, **scope, at=t1.replace(hour=2))
        assert (parallel.status, parallel.reason) == ("complete", "one_active_version")
        assert [(row.artifact, row.instance, row.started_at, row.ended_at) for row in parallel.candidates] == [
            ("stable", "one", t1, None), ("mirror", None, t1.replace(hour=1), t2),
        ]
        assert all(row.artifacts == ("mirror", "stable") and row.snapshot == first for row in parallel.candidates)
        assert parallel.candidates[1].release is None

        mixed = resolve_deployment(reader, identity, **scope, at=t2)
        assert (mixed.status, mixed.reason) == ("ambiguous_version", "multiple_active_versions")
        assert {candidate.commit for candidate in mixed.candidates} == {first_commit, second_commit}
        pending = resolve_deployment(reader, identity, **scope, at=t2, instance="two")
        assert pending.status == "snapshot_not_ready"
        assert pending.candidates[0].snapshot is None
        assert pending.candidates[0].snapshot_metadata is None
        assert (pending.candidates[0].artifact, pending.candidates[0].started_at) == ("candidate", t2)

        snapshot["commit"] = second_commit
        second = import_snapshot(connection, snapshot)
        assert resolve_deployment(reader, identity, **scope, at=t2, artifact="candidate") == pending
        promote_snapshot(connection, service, second.commit)
        active = resolve_deployment(reader, identity, **scope, at=t2, artifact="candidate")
        assert active.status == "complete"
        assert active.candidates[0].snapshot == second

        assert end_deployment(connection, stable, t3)
        assert end_deployment(connection, rollout, t4)
        assert end_deployment(connection, rollout, t4)
        record_deployment(
            connection, **scope, artifact="stable", commit=first_commit, instance="two", started_at=t4,
            release="demo-v1",
        )
        assert resolve_deployment(reader, identity, **scope, at=t3, instance="one").status == "no_version"
        previous = resolve_deployment(reader, identity, **scope, at=t3).candidates[0]
        assert (previous.snapshot, previous.started_at, previous.ended_at) == (second, t2, t4)
        rollback = resolve_deployment(reader, identity, **scope, at=t4).candidates[0]
        assert (rollback.snapshot, rollback.started_at, rollback.ended_at, rollback.release) == (
            first, t4, None, "demo-v1",
        )
        assert resolve_deployment(reader, identity, **scope, at=t2).status == "ambiguous_version"

    with psycopg.connect(db_dsn) as admin:
        audits = admin.execute(
            "SELECT snapshot_ids FROM access_audit WHERE action = 'resolve_deployment' ORDER BY id"
        ).fetchall()
    assert audits[:4] == [([first.snapshot_id],), ([first.snapshot_id],), ([first.snapshot_id],), ([],)]
    assert audits[-1] == (sorted([first.snapshot_id, second.snapshot_id]),)
