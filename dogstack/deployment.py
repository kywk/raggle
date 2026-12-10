"""Record deployment intervals and resolve the snapshots active at an instant."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from psycopg import Connection
from psycopg.rows import tuple_row

from dogstack.access import ReaderIdentity, authorized_read
from dogstack.store import SnapshotRef

DeploymentStatus = Literal["complete", "no_version", "ambiguous_version", "snapshot_not_ready"]


@dataclass(frozen=True, slots=True)
class DeploymentCandidate:
    commit: str
    artifacts: tuple[str, ...]
    snapshot: SnapshotRef | None


@dataclass(frozen=True, slots=True)
class DeploymentResolution:
    status: DeploymentStatus
    reason: str
    candidates: tuple[DeploymentCandidate, ...] = ()


class DeploymentConflict(ValueError):
    """An existing deployment interval disagrees with the write."""


def _require_aware(value: datetime) -> None:
    if value.utcoffset() is None:
        raise ValueError("deployment times must include a timezone")


def record_deployment(
    connection: Connection,
    *,
    environment: str,
    service: str,
    artifact: str,
    commit: str,
    started_at: datetime,
    ended_at: datetime | None = None,
    instance: str | None = None,
) -> int:
    """Append an interval, including one whose release is still pending."""
    _require_aware(started_at)
    if ended_at is not None:
        _require_aware(ended_at)
    with connection.transaction(), connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            """INSERT INTO deployment (environment, service_id, artifact, commit_sha, started_at, ended_at, instance)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (service_id, environment, artifact, instance, started_at) DO NOTHING
               RETURNING id""",
            (environment, service, artifact, commit, started_at, ended_at, instance),
        )
        row = cursor.fetchone()
        if row is not None:
            return row[0]

        cursor.execute(
            """SELECT id, commit_sha, ended_at FROM deployment
               WHERE environment = %s AND service_id = %s AND artifact = %s
                 AND instance IS NOT DISTINCT FROM %s AND started_at = %s""",
            (environment, service, artifact, instance, started_at),
        )
        deployment_id, existing_commit, existing_end = cursor.fetchone()
        if existing_commit != commit or (ended_at is not None and existing_end != ended_at):
            raise DeploymentConflict("deployment identity already has a different commit or end time")
        return deployment_id


def end_deployment(connection: Connection, deployment_id: int, ended_at: datetime) -> bool:
    """Close an open interval. A retry can repeat the same end time."""
    _require_aware(ended_at)
    with connection.transaction(), connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            "UPDATE deployment SET ended_at = %s WHERE id = %s AND ended_at IS NULL RETURNING id",
            (ended_at, deployment_id),
        )
        if cursor.fetchone() is not None:
            return True

        cursor.execute("SELECT ended_at FROM deployment WHERE id = %s", (deployment_id,))
        row = cursor.fetchone()
        if row is None:
            return False
        if row[0] != ended_at:
            raise DeploymentConflict("deployment already has a different end time")
        return True


def resolve_deployment(
    connection: Connection,
    reader: ReaderIdentity,
    *,
    environment: str,
    service: str,
    at: datetime,
    instance: str | None = None,
    artifact: str | None = None,
) -> DeploymentResolution:
    """Resolve a deployment with current dataset authorization."""
    _require_aware(at)
    with authorized_read(connection, reader, "resolve_deployment") as scope:
        if scope is None or not scope.allows_service(service):
            return DeploymentResolution("no_version", "no_version")
        result = _resolve_deployment(
            connection, environment=environment, service=service, at=at, instance=instance, artifact=artifact,
        )
        scope.match(*(candidate.snapshot for candidate in result.candidates if candidate.snapshot is not None))
        return result


def _resolve_deployment(
    connection: Connection,
    *,
    environment: str,
    service: str,
    at: datetime,
    instance: str | None = None,
    artifact: str | None = None,
) -> DeploymentResolution:
    """Resolve an instant in a deployment interval with an exclusive end."""
    with connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            """SELECT d.commit_sha, array_agg(DISTINCT d.artifact ORDER BY d.artifact),
                      s.id, s.content_digest
               FROM deployment AS d
               LEFT JOIN (
                   snapshot AS s JOIN snapshot_release AS r ON r.snapshot_id = s.id
               ) ON s.service_id = d.service_id AND s.commit_sha = d.commit_sha
               WHERE d.environment = %s AND d.service_id = %s
                 AND d.started_at <= %s AND (d.ended_at IS NULL OR d.ended_at > %s)
                 AND (%s::text IS NULL OR d.instance = %s)
                 AND (%s::text IS NULL OR d.artifact = %s)
               GROUP BY d.commit_sha, s.id, s.content_digest
               ORDER BY d.commit_sha""",
            (environment, service, at, at, instance, instance, artifact, artifact),
        )
        candidates = tuple(
            DeploymentCandidate(
                commit, tuple(artifacts),
                SnapshotRef(snapshot_id, service, commit, digest) if snapshot_id is not None else None,
            )
            for commit, artifacts, snapshot_id, digest in cursor
        )

    if not candidates:
        return DeploymentResolution("no_version", "no_version")
    if len(candidates) > 1:
        return DeploymentResolution("ambiguous_version", "multiple_active_versions", candidates)
    if candidates[0].snapshot is None:
        return DeploymentResolution("snapshot_not_ready", "release_not_available", candidates)
    return DeploymentResolution("complete", "one_active_version", candidates)
