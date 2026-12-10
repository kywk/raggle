from datetime import UTC, datetime
from pathlib import Path

import psycopg

from dogstack.deployment import end_deployment, record_deployment, resolve_deployment
from dogstack.snapshot import read_json
from dogstack.store import import_snapshot, promote_snapshot

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "demo-claims-api.snapshot.json"


def test_rollout_rollback_and_pending_release(db_dsn):
    snapshot = read_json(FIXTURE)
    service = snapshot["service"]
    first_commit = snapshot["commit"]
    second_commit = "f" * 40
    t1, t2, t3, t4 = (datetime(2025, 1, day, tzinfo=UTC) for day in range(1, 5))
    scope = {"service": service, "environment": "demo-stage"}
    with psycopg.connect(db_dsn) as connection:
        connection.execute("INSERT INTO dataset VALUES ('demo-api', 'demo-owner')")
        connection.execute("INSERT INTO service VALUES (%s, 'demo-api')", (service,))

        first = import_snapshot(connection, snapshot)
        promote_snapshot(connection, service, first_commit)
        stable = record_deployment(
            connection, **scope, artifact="stable", commit=first_commit, instance="one", started_at=t1,
        )
        rollout = record_deployment(
            connection, **scope, artifact="candidate", commit=second_commit, instance="two", started_at=t2,
        )
        assert record_deployment(
            connection, **scope, artifact="candidate", commit=second_commit, instance="two", started_at=t2,
        ) == rollout

        early = resolve_deployment(connection, **scope, at=t1)
        assert early.status == "complete"
        assert early.candidates[0].snapshot == first
        mixed = resolve_deployment(connection, **scope, at=t2)
        assert (mixed.status, mixed.reason) == ("ambiguous_version", "multiple_active_versions")
        assert {candidate.commit for candidate in mixed.candidates} == {first_commit, second_commit}
        pending = resolve_deployment(connection, **scope, at=t2, instance="two")
        assert pending.status == "snapshot_not_ready"
        assert pending.candidates[0].snapshot is None

        snapshot["commit"] = second_commit
        second = import_snapshot(connection, snapshot)
        assert resolve_deployment(connection, **scope, at=t2, artifact="candidate") == pending
        promote_snapshot(connection, service, second.commit)
        active = resolve_deployment(connection, **scope, at=t2, artifact="candidate")
        assert active.status == "complete"
        assert active.candidates[0].snapshot == second

        assert end_deployment(connection, stable, t3)
        assert end_deployment(connection, rollout, t4)
        assert end_deployment(connection, rollout, t4)
        record_deployment(
            connection, **scope, artifact="stable", commit=first_commit, instance="two", started_at=t4,
        )
        assert resolve_deployment(connection, **scope, at=t3, instance="one").status == "no_version"
        assert resolve_deployment(connection, **scope, at=t3).candidates[0].snapshot == second
        assert resolve_deployment(connection, **scope, at=t4).candidates[0].snapshot == first
        assert resolve_deployment(connection, **scope, at=t2).status == "ambiguous_version"
