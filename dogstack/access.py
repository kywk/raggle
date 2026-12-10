"""Bind readers and authorize each knowledge read against current configuration."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from psycopg import Connection
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from dogstack.store import SnapshotRef


@dataclass(frozen=True, slots=True)
class ReaderIdentity:
    consumer: str
    purpose: str
    user_id: str
    project: str
    workspace: str
    task_id: str | None = None
    expires_at: datetime | None = None


@dataclass(slots=True)
class ReadScope:
    connection: Connection
    audiences: tuple[str, ...]
    dataset_ids: frozenset[str]
    _matched_ids: set[int] = field(default_factory=set, init=False)

    def allows_service(self, service: str) -> bool:
        with self.connection.cursor(row_factory=tuple_row) as cursor:
            cursor.execute("SELECT dataset_id FROM service WHERE id = %s", (service,))
            row = cursor.fetchone()
        return row is not None and row[0] in self.dataset_ids

    def match(self, *snapshots: SnapshotRef) -> None:
        self._matched_ids.update(snapshot.snapshot_id for snapshot in snapshots)


def record_read_audit(
    connection: Connection, reader: ReaderIdentity, action: str, snapshot_ids: list[int] | None = None,
) -> None:
    connection.execute(
        """INSERT INTO access_audit (
               action, consumer_id, purpose, user_id, project_id, workspace_id, task_id, snapshot_ids
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (action, reader.consumer, reader.purpose, reader.user_id, reader.project,
         reader.workspace, reader.task_id, snapshot_ids or []),
    )


@contextmanager
def authorized_read(
    connection: Connection, reader: ReaderIdentity, action: str,
) -> Iterator[ReadScope | None]:
    """Open a fresh, audited read scope on the consumer's DB connection."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("knowledge reads require an idle connection")
    with connection.transaction(), connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        cursor.execute(
            """SELECT audiences FROM consumer
               WHERE id = %s AND project_id = %s AND workspace_id = %s AND db_role = session_user
                 AND pg_has_role(session_user, 'dogstack_app', 'USAGE')""",
            (reader.consumer, reader.project, reader.workspace),
        )
        binding = cursor.fetchone()
        expires = reader.expires_at
        unexpired = expires is None or (expires.utcoffset() is not None and expires > datetime.now(UTC))
        valid = binding is not None and reader.user_id.strip() and reader.purpose.strip() and unexpired
        audiences = tuple(binding[0]) if valid else ()
        cursor.execute(
            """SELECT set_config('dogstack.consumer', %s, true), set_config('dogstack.purpose', %s, true),
                      set_config('dogstack.project', %s, true), set_config('dogstack.workspace', %s, true),
                      set_config('dogstack.user_id', %s, true), set_config('dogstack.audiences', %s, true),
                      set_config('dogstack.graph_snapshots', '', true)""",
            (reader.consumer, reader.purpose, reader.project, reader.workspace,
             reader.user_id if valid else "", ",".join(audiences)),
        )
        scope = None
        if valid:
            cursor.execute(
                "SELECT dataset_id FROM dataset_reader WHERE consumer_id = %s AND purpose = %s",
                (reader.consumer, reader.purpose),
            )
            scope = ReadScope(connection, audiences, frozenset(row[0] for row in cursor))
        yield scope
        record_read_audit(connection, reader, action, sorted(scope._matched_ids) if scope else [])
