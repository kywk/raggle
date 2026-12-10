"""Rank visible entity summaries within the selected snapshots."""

from dataclasses import dataclass
from typing import Literal

from psycopg import Connection
from psycopg.rows import tuple_row

from dogstack.access import ReaderIdentity, authorized_read
from dogstack.store import SnapshotRef


@dataclass(frozen=True, slots=True)
class SearchHit:
    snapshot: SnapshotRef
    kind: str
    id: str
    title: str
    summary: str
    required_roles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SearchResult:
    status: Literal["complete", "no_version"]
    hits: tuple[SearchHit, ...] = ()


def search(
    connection: Connection,
    reader: ReaderIdentity,
    *,
    text: str,
    kind: str | None = None,
    service: str | None = None,
    commit: str | None = None,
    limit: int = 20,
) -> SearchResult:
    """Search the latest release per service, or an explicitly requested commit."""
    if limit <= 0:
        raise ValueError("search limit must be positive")
    query = text.strip()

    with authorized_read(connection, reader, "search") as scope:
        if scope is None or not scope.dataset_ids or not scope.audiences or not query:
            return SearchResult("no_version")

        with scope.connection.cursor(row_factory=tuple_row) as cursor:
            cursor.execute("SET LOCAL pg_trgm.word_similarity_threshold = '0.6'")
            cursor.execute(
                """WITH selected_snapshots AS (
                       SELECT DISTINCT ON (s.service_id) s.id, s.service_id, s.commit_sha, s.content_digest
                       FROM snapshot AS s
                       JOIN service AS svc ON svc.id = s.service_id
                       LEFT JOIN snapshot_release AS r ON r.snapshot_id = s.id
                       WHERE svc.dataset_id = ANY(%(datasets)s::text[])
                         AND (%(service)s::text IS NULL OR s.service_id = %(service)s)
                         AND (s.commit_sha = %(commit)s OR (%(commit)s::text IS NULL AND r.snapshot_id IS NOT NULL))
                       ORDER BY s.service_id, r.released_at DESC NULLS LAST, s.id DESC
                   )
                   SELECT s.id, s.service_id, s.commit_sha, s.content_digest,
                          e.kind, e.id, e.title, e.summary, e.required_roles
                   FROM selected_snapshots AS s JOIN entity AS e ON e.snapshot_id = s.id
                   WHERE e.audiences && %(audiences)s::text[]
                     AND (%(kind)s::text IS NULL OR e.kind = %(kind)s)
                     AND (e.title = %(query)s OR e.keywords @> ARRAY[%(query)s]::text[]
                          OR e.title %%> %(query)s OR e.summary %%> %(query)s)
                   ORDER BY (e.title = %(query)s) DESC,
                            (e.keywords @> ARRAY[%(query)s]::text[]) DESC,
                            GREATEST(word_similarity(%(query)s, e.title), word_similarity(%(query)s, e.summary)) DESC,
                            word_similarity(%(query)s, e.title) DESC,
                            s.service_id, e.kind, e.id
                   LIMIT %(limit)s""",
                {
                    "datasets": list(scope.dataset_ids), "audiences": list(scope.audiences),
                    "service": service, "commit": commit, "kind": kind, "query": query, "limit": limit,
                },
            )
            hits = tuple(
                SearchHit(SnapshotRef(snapshot_id, svc, sha, digest), entity_kind, entity_id, title, summary, tuple(roles))
                for snapshot_id, svc, sha, digest, entity_kind, entity_id, title, summary, roles in cursor
            )

        if not hits:
            return SearchResult("no_version")
        scope.match(*(hit.snapshot for hit in hits))
        return SearchResult("complete", hits)
