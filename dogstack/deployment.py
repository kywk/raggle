"""Record deployment intervals and resolve the snapshots active at an instant."""

from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Literal

from psycopg import Connection
from psycopg.rows import dict_row, tuple_row

from dogstack.access import ReaderIdentity, authorized_read
from dogstack.store import SnapshotRef

DeploymentStatus = Literal["complete", "no_version", "ambiguous_version", "snapshot_not_ready"]


@dataclass(frozen=True, slots=True)
class ExtractorMetadata:
    name: str
    version: str


@dataclass(frozen=True, slots=True)
class SnapshotMetadata:
    service: str
    repo: str
    commit: str
    snapshot_ref: str
    content_digest: str
    extractor: ExtractorMetadata


@dataclass(frozen=True, slots=True)
class DeploymentCandidate:
    commit: str
    artifacts: tuple[str, ...]
    snapshot: SnapshotRef | None
    started_at: datetime
    ended_at: datetime | None
    instance: str | None
    artifact: str
    release: str | None
    snapshot_metadata: SnapshotMetadata | None


@dataclass(frozen=True, slots=True)
class DeploymentResolution:
    status: DeploymentStatus
    reason: str
    candidates: tuple[DeploymentCandidate, ...] = ()

    def to_json_dict(self) -> dict:
        """Serialize interval timestamps consistently for CLI and MCP."""
        result = asdict(self)
        for candidate in result["candidates"]:
            candidate["started_at"] = candidate["started_at"].isoformat()
            if candidate["ended_at"] is not None:
                candidate["ended_at"] = candidate["ended_at"].isoformat()
        return result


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
    release: str | None = None,
) -> int:
    """Append an interval, including one whose release is still pending."""
    _require_aware(started_at)
    if ended_at is not None:
        _require_aware(ended_at)
    with connection.transaction(), connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            """INSERT INTO deployment (
                   environment, service_id, artifact, commit_sha, started_at, ended_at, instance, release_label
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (service_id, environment, artifact, instance, started_at) DO NOTHING
               RETURNING id""",
            (environment, service, artifact, commit, started_at, ended_at, instance, release),
        )
        row = cursor.fetchone()
        if row is not None:
            return row[0]

        cursor.execute(
            """SELECT id, commit_sha, ended_at, release_label FROM deployment
               WHERE environment = %s AND service_id = %s AND artifact = %s
                 AND instance IS NOT DISTINCT FROM %s AND started_at = %s""",
            (environment, service, artifact, instance, started_at),
        )
        deployment_id, existing_commit, existing_end, existing_release = cursor.fetchone()
        if existing_commit != commit or (ended_at is not None and existing_end != ended_at):
            raise DeploymentConflict("deployment identity already has a different commit or end time")
        if release is not None and existing_release != release:
            raise DeploymentConflict("deployment identity already has a different release label")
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
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """SELECT d.commit_sha, d.started_at, d.ended_at, d.instance, d.artifact, d.release_label,
                      s.id AS snapshot_id, s.content_digest, s.repo,
                      s.extractor->>'name' AS extractor_name, s.extractor->>'version' AS extractor_version
               FROM deployment AS d
               LEFT JOIN (
                   snapshot AS s JOIN snapshot_release AS r ON r.snapshot_id = s.id
               ) ON s.service_id = d.service_id AND s.commit_sha = d.commit_sha
               WHERE d.environment = %s AND d.service_id = %s
                 AND d.started_at <= %s AND (d.ended_at IS NULL OR d.ended_at > %s)
                 AND (%s::text IS NULL OR d.instance = %s)
                 AND (%s::text IS NULL OR d.artifact = %s)
               ORDER BY d.commit_sha, d.started_at, d.artifact, d.instance NULLS FIRST""",
            (environment, service, at, at, instance, instance, artifact, artifact),
        )
        rows = cursor.fetchall()

    artifacts = defaultdict(set)
    for row in rows:
        artifacts[row["commit_sha"]].add(row["artifact"])
    artifacts_by_commit = {commit: tuple(sorted(labels)) for commit, labels in artifacts.items()}

    candidates = []
    for row in rows:
        commit = row["commit_sha"]
        snapshot = metadata = None
        if row["snapshot_id"] is not None:
            snapshot = SnapshotRef(row["snapshot_id"], service, commit, row["content_digest"])
            metadata = SnapshotMetadata(
                service=service, repo=row["repo"], commit=commit, snapshot_ref=commit,
                content_digest=snapshot.content_digest,
                extractor=ExtractorMetadata(row["extractor_name"], row["extractor_version"]),
            )
        candidates.append(
            DeploymentCandidate(
                commit=commit, artifacts=artifacts_by_commit[commit], snapshot=snapshot,
                started_at=row["started_at"].astimezone(UTC),
                ended_at=row["ended_at"].astimezone(UTC) if row["ended_at"] is not None else None,
                instance=row["instance"], artifact=row["artifact"], release=row["release_label"],
                snapshot_metadata=metadata,
            ),
        )

    if not candidates:
        return DeploymentResolution("no_version", "no_version")
    if len(artifacts_by_commit) > 1:
        return DeploymentResolution("ambiguous_version", "multiple_active_versions", tuple(candidates))
    if candidates[0].snapshot is None:
        return DeploymentResolution("snapshot_not_ready", "release_not_available", tuple(candidates))
    return DeploymentResolution("complete", "one_active_version", tuple(candidates))
