"""Authorize exact entity reads and the source selection used for catalog export."""

from dataclasses import dataclass
from typing import Literal

from psycopg import Connection
from psycopg.rows import dict_row

from dogstack.access import ReaderIdentity, ReadScope, authorized_read
from dogstack.store import SnapshotRef, select_snapshot


@dataclass(frozen=True, slots=True)
class EntitySelection:
    status: Literal["complete", "no_version"]
    snapshot: SnapshotRef | None = None
    entities: tuple[dict, ...] = ()


def _select_entities(
    scope: ReadScope,
    service: str,
    commit: str | None,
    *,
    kind: str | None = None,
    entity_id: str | None = None,
    catalog: bool = False,
) -> EntitySelection:
    if not scope.allows_service(service):
        return EntitySelection("no_version")
    snapshot = select_snapshot(scope.connection, service, commit, released_only=catalog)
    if snapshot is None:
        return EntitySelection("no_version")

    with scope.connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """SELECT kind, id, title, summary, keywords, audiences, required_roles, evidence_ids, attributes
               FROM entity WHERE snapshot_id = %(snapshot_id)s AND audiences && %(audiences)s::text[]
                 AND (%(kind)s::text IS NULL OR kind = %(kind)s)
                 AND (%(entity_id)s::text IS NULL OR id = %(entity_id)s)
                 AND (NOT %(catalog)s OR kind = 'feature' OR (kind = 'operation' AND attributes->>'effect' = 'read'))
               ORDER BY id, kind""",
            {"snapshot_id": snapshot.snapshot_id, "audiences": list(scope.audiences),
             "kind": kind, "entity_id": entity_id, "catalog": catalog},
        )
        entities = tuple(cursor)
    if not entities and (entity_id is not None or not scope.allows_service(service)):
        return EntitySelection("no_version")
    scope.match(snapshot)
    return EntitySelection("complete", snapshot, entities)


def read_entity(
    connection: Connection,
    reader: ReaderIdentity,
    *,
    service: str,
    kind: str,
    entity_id: str,
    commit: str | None = None,
) -> EntitySelection:
    """Look up an entity with current access, including when its commit was cached."""
    with authorized_read(connection, reader, "get") as scope:
        if scope is None:
            return EntitySelection("no_version")
        return _select_entities(scope, service, commit, kind=kind, entity_id=entity_id)


def select_catalog_source(
    connection: Connection, reader: ReaderIdentity, *, service: str, commit: str | None = None,
) -> EntitySelection:
    """Select the permitted features and read operations in a formal snapshot."""
    with authorized_read(connection, reader, "export_catalog") as scope:
        if scope is None:
            return EntitySelection("no_version")
        return _select_entities(scope, service, commit, catalog=True)
