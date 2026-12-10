from pathlib import Path

import psycopg
import pytest

from dogstack.snapshot import read_json
from dogstack.store import SnapshotConflict, import_snapshot, promote_snapshot, select_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture
def registered_service(db_dsn):
    snapshot = read_json(FIXTURES / "demo-policyholder-web.snapshot.json")
    with psycopg.connect(db_dsn) as connection:
        connection.execute("INSERT INTO dataset VALUES ('demo-web', 'demo-owner')")
        connection.execute("INSERT INTO service VALUES (%s, 'demo-web')", (snapshot["service"],))
    return snapshot


def test_retry_keeps_identity_and_conflict_preserves_original(db_dsn, registered_service):
    snapshot = registered_service
    with psycopg.connect(db_dsn) as connection:
        original = import_snapshot(connection, snapshot)
        assert import_snapshot(connection, dict(reversed(list(snapshot.items())))) == original
        snapshot["entities"][0]["title"] = "內容有改動"
        with pytest.raises(SnapshotConflict, match="stored digest .* differs from"):
            import_snapshot(connection, snapshot)
        assert select_snapshot(connection, original.service, original.commit) == original
        assert connection.execute("SELECT count(*) FROM entity").fetchone() == (3,)


def test_uncommitted_or_aborted_import_never_replaces_latest_release(db_dsn, registered_service):
    snapshot = registered_service
    with psycopg.connect(db_dsn) as writer, psycopg.connect(db_dsn, autocommit=True) as reader:
        original = import_snapshot(writer, snapshot)
        promote_snapshot(writer, original.service, original.commit)
        snapshot["commit"] = "a" * 40

        with pytest.raises(RuntimeError, match="interrupted"):
            with writer.transaction():
                unpublished = import_snapshot(writer, snapshot)
                promote_snapshot(writer, unpublished.service, unpublished.commit)
                assert select_snapshot(reader, original.service) == original
                assert select_snapshot(reader, unpublished.service, unpublished.commit) is None
                raise RuntimeError("interrupted")

        assert select_snapshot(reader, original.service) == original
        assert select_snapshot(reader, unpublished.service, unpublished.commit) is None


def test_preview_requires_explicit_selection_and_release_order_survives_retry(db_dsn, registered_service):
    snapshot = registered_service
    with psycopg.connect(db_dsn) as connection:
        first = import_snapshot(connection, snapshot)
        assert select_snapshot(connection, first.service) is None
        assert select_snapshot(connection, first.service, first.commit) == first
        assert select_snapshot(connection, first.service, first.commit, released_only=True) is None

        assert promote_snapshot(connection, first.service, first.commit) == first
        snapshot["commit"] = "b" * 40
        second = import_snapshot(connection, snapshot)
        assert select_snapshot(connection, first.service) == first
        assert select_snapshot(connection, second.service, second.commit, released_only=True) is None

        assert promote_snapshot(connection, second.service, second.commit) == second
        assert promote_snapshot(connection, first.service, first.commit) == first
        assert select_snapshot(connection, first.service) == second
        assert select_snapshot(connection, first.service, first.commit, released_only=True) == first
