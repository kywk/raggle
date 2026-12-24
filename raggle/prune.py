"""Clear the symbol layer of releases nobody can still be running."""

from dataclasses import dataclass

from psycopg import Connection
from psycopg.rows import tuple_row

from raggle.store import SnapshotRef

_SUPERSEDED = """
    SELECT s.id, s.service_id, s.commit_sha, s.content_digest
    FROM snapshot AS s JOIN snapshot_release AS r ON r.snapshot_id = s.id
    WHERE (%(service)s::text IS NULL OR s.service_id = %(service)s)
      AND (%(id)s::bigint IS NULL OR s.id = %(id)s)
      AND s.id <> (
          SELECT latest.id FROM snapshot AS latest JOIN snapshot_release AS lr ON lr.snapshot_id = latest.id
          WHERE latest.service_id = s.service_id ORDER BY lr.released_at DESC, latest.id DESC LIMIT 1
      )
      AND NOT EXISTS (
          SELECT FROM deployment AS d WHERE (d.service_id, d.commit_sha) = (s.service_id, s.commit_sha)
      )
      AND EXISTS (SELECT FROM entity AS e WHERE e.snapshot_id = s.id AND e.kind = 'symbol')
    ORDER BY s.service_id, s.id"""

_UNUSED_EVIDENCE = """
    FROM evidence AS v WHERE v.snapshot_id = %(id)s AND v.id NOT IN (
        SELECT unnest(evidence_ids) FROM entity WHERE snapshot_id = %(id)s AND kind <> 'symbol'
        UNION ALL
        SELECT unnest(evidence_ids) FROM relation
        WHERE snapshot_id = %(id)s AND 'symbol' NOT IN (source_kind, target_kind)
        UNION ALL
        SELECT target_id FROM relation
        WHERE snapshot_id = %(id)s AND target_kind = 'evidence' AND source_kind <> 'symbol'
        UNION ALL
        SELECT unnest(evidence_ids) FROM coverage_gap
        WHERE snapshot_id = %(id)s AND scope_kind IS DISTINCT FROM 'symbol'
    )"""


@dataclass(frozen=True, slots=True)
class PrunedSnapshot:
    snapshot: SnapshotRef
    symbols: int
    relations: int
    evidence: int


def prune_symbols(
    connection: Connection, service: str | None = None, *, dry_run: bool = False,
) -> tuple[PrunedSnapshot, ...]:
    """Clear symbols, their relations and evidence, and record that in each snapshot.

    Previews, the latest release of each service and every deployed commit keep theirs.
    Only the owner of the tables may do this. Each snapshot is cleared in one transaction.
    """
    pruned = []
    with connection.cursor(row_factory=tuple_row) as cursor:
        with connection.transaction():
            # Asks for the owner's rights even when there is nothing to clear.
            cursor.execute("LOCK TABLE deployment, snapshot_release IN SHARE MODE")
            candidates = cursor.execute(_SUPERSEDED, {"service": service, "id": None}).fetchall()
        for candidate in candidates:
            with connection.transaction():
                # A commit deployed since the list was read keeps its symbols.
                cursor.execute("LOCK TABLE deployment, snapshot_release IN SHARE MODE")
                row = cursor.execute(_SUPERSEDED, {"service": service, "id": candidate[0]}).fetchone()
                if row is None:
                    continue
                counts = []
                # Evidence goes first, while what refers to it is still there.
                for statement in (
                    _UNUSED_EVIDENCE,
                    "FROM relation WHERE snapshot_id = %(id)s AND 'symbol' IN (source_kind, target_kind)",
                    "FROM entity WHERE snapshot_id = %(id)s AND kind = 'symbol'",
                ):
                    if dry_run:
                        counts.append(cursor.execute("SELECT count(*) " + statement, {"id": row[0]}).fetchone()[0])
                    else:
                        counts.append(cursor.execute("DELETE " + statement, {"id": row[0]}).rowcount)
                if not dry_run:
                    cursor.execute(
                        "DELETE FROM coverage_gap WHERE snapshot_id = %s AND scope_kind = 'symbol'", (row[0],),
                    )
                    cursor.execute(
                        """INSERT INTO coverage_gap (snapshot_id, ordinal, kind, reason, evidence_ids)
                           SELECT %s, coalesce(max(ordinal), -1) + 1, 'symbols_pruned',
                                  '符號層級已清除：' || to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD'), '{}'
                           FROM coverage_gap WHERE snapshot_id = %s""",
                        (row[0], row[0]),
                    )
                evidence, relations, symbols = counts
                pruned.append(PrunedSnapshot(SnapshotRef(*row), symbols, relations, evidence))
    return tuple(pruned)
