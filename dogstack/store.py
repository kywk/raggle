"""Publish immutable snapshots and select their versions."""

import hashlib
import json
from dataclasses import dataclass

from psycopg import Connection, Cursor
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from dogstack.snapshot import validate_snapshot


@dataclass(frozen=True, slots=True)
class SnapshotRef:
    snapshot_id: int
    service: str
    commit: str
    content_digest: str


class SnapshotConflict(ValueError):
    """A service and commit already identify different snapshot content."""


_ENTITY_COLUMNS = {
    "kind", "id", "title", "summary", "keywords", "audiences", "required_roles", "evidence_ids",
}


def _effective_entity(item: dict) -> dict:
    sources = {key: "extracted" for key in (
        "title", "summary", "keywords", "audiences", "required_roles", "effect"
    ) if key in item}
    sources.update(item.get("field_sources", {}))
    effective = dict(item, field_sources=sources)
    for key, fallback in (("audiences", []), ("required_roles", []), ("effect", "write")):
        if sources.get(key) == "ai_proposed":
            effective[key] = fallback
    return effective


def _insert_contents(cursor: Cursor, snapshot_id: int, snapshot: dict) -> None:
    service = snapshot["service"]
    cursor.executemany(
        """INSERT INTO entity (
               snapshot_id, kind, id, title, summary, keywords, audiences,
               required_roles, evidence_ids, attributes
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        [
            (
                snapshot_id, item["kind"], item["id"], item["title"], item["summary"],
                item["keywords"], item.get("audiences", []), item.get("required_roles", []),
                item["evidence_ids"], Jsonb({key: item[key] for key in item.keys() - _ENTITY_COLUMNS}),
            )
            for item in map(_effective_entity, snapshot["entities"])
        ],
    )
    cursor.executemany(
        "INSERT INTO evidence (snapshot_id, id, location) VALUES (%s, %s, %s)",
        [
            (snapshot_id, item["id"], Jsonb({key: value for key, value in item.items() if key != "id"}))
            for item in snapshot["evidence"]
        ],
    )
    cursor.executemany(
        """INSERT INTO relation (
               snapshot_id, ordinal, kind, source_service, source_kind, source_id,
               target_service, target_kind, target_id, field_path, evidence_ids, origin
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        [
            (
                snapshot_id, index, item["kind"], item["source"].get("service", service),
                item["source"]["kind"], item["source"]["id"], item["target"].get("service", service),
                item["target"]["kind"], item["target"]["id"], item.get("field_path"), item["evidence_ids"],
                item.get("origin"),
            )
            for index, item in enumerate(snapshot["relations"])
        ],
    )
    cursor.executemany(
        """INSERT INTO coverage_gap (
               snapshot_id, ordinal, kind, reason, scope_kind, scope_id, evidence_ids
           ) VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        [
            (
                snapshot_id, index, item["kind"], item["reason"], item.get("scope", {}).get("kind"),
                item.get("scope", {}).get("id"), item["evidence_ids"],
            )
            for index, item in enumerate(snapshot["coverage_gaps"])
        ],
    )
    cursor.executemany(
        "INSERT INTO card (snapshot_id, id, operation_id, template) VALUES (%s, %s, %s, %s)",
        [
            (snapshot_id, item["id"], item["operation_id"], Jsonb(item["template"]))
            for item in snapshot.get("cards", ())
        ],
    )


def import_snapshot(connection: Connection, snapshot: dict) -> SnapshotRef:
    """Validate and atomically store a preview for a registered service."""
    validate_snapshot(snapshot)
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    digest = f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
    service, commit = snapshot["service"], snapshot["commit"]
    with connection.transaction(), connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            """INSERT INTO snapshot (
                   service_id, commit_sha, content_digest, schema_version, repo, extractor, config_digest
               ) VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (service_id, commit_sha) DO NOTHING
               RETURNING id, service_id, commit_sha, content_digest""",
            (service, commit, digest, snapshot["schema_version"], snapshot["repo"],
             Jsonb(snapshot["extractor"]), snapshot["config_digest"]),
        )
        row = cursor.fetchone()
        if row is not None:
            _insert_contents(cursor, row[0], snapshot)
            return SnapshotRef(*row)

        cursor.execute(
            """SELECT id, service_id, commit_sha, content_digest
               FROM snapshot WHERE service_id = %s AND commit_sha = %s""",
            (service, commit),
        )
        existing = SnapshotRef(*cursor.fetchone())
        if existing.content_digest != digest:
            raise SnapshotConflict(
                f"{service} at {commit}: stored digest {existing.content_digest} differs from {digest}"
            )
        return existing


def promote_snapshot(connection: Connection, service: str, commit: str) -> SnapshotRef | None:
    """Release a stored snapshot; a retry preserves its original release order."""
    with connection.transaction(), connection.cursor(row_factory=tuple_row) as cursor:
        snapshot = select_snapshot(connection, service, commit)
        if snapshot is not None:
            cursor.execute(
                "INSERT INTO snapshot_release (snapshot_id) VALUES (%s) ON CONFLICT DO NOTHING",
                (snapshot.snapshot_id,),
            )
        return snapshot


def select_snapshot(
    connection: Connection,
    service: str,
    commit: str | None = None,
    *,
    released_only: bool = False,
) -> SnapshotRef | None:
    """Resolve an explicit commit or the latest release when no commit is supplied."""
    with connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            """SELECT s.id, s.service_id, s.commit_sha, s.content_digest
               FROM snapshot AS s LEFT JOIN snapshot_release AS r ON r.snapshot_id = s.id
               WHERE s.service_id = %s
                 AND (%s::text IS NULL OR s.commit_sha = %s)
                 AND (NOT %s OR r.snapshot_id IS NOT NULL)
               ORDER BY r.released_at DESC NULLS LAST, s.id DESC
               LIMIT 1""",
            (service, commit, commit, released_only or commit is None),
        )
        row = cursor.fetchone()
    return SnapshotRef(*row) if row is not None else None
