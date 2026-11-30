"""Publish immutable snapshots and query them through a source access policy."""

import json
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path

from dogstack.deployments import Deployment, DeploymentResolution, resolve_deployment
from dogstack.snapshot import validate_snapshot


_INDEX_VERSION = 1
_SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_ref TEXT PRIMARY KEY NOT NULL,
    service TEXT NOT NULL,
    repo TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    extractor_name TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    config_digest TEXT NOT NULL,
    content_digest TEXT NOT NULL,
    preview INTEGER NOT NULL CHECK (preview IN (0, 1)),
    manifest TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS snapshots_by_commit
    ON snapshots (service, commit_sha, preview, snapshot_ref);
CREATE TABLE IF NOT EXISTS snapshot_relations (
    snapshot_ref TEXT NOT NULL REFERENCES snapshots (snapshot_ref),
    target_key TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (snapshot_ref, target_key, ordinal)
);
PRAGMA user_version = {_INDEX_VERSION};
COMMIT;
"""

_OPERATION_FIELDS = ("provider", "protocol", "version", "method", "route", "name")


class SnapshotConflictError(ValueError):
    """An existing snapshot reference was reused for a different publication."""


@dataclass(frozen=True)
class SnapshotVersion:
    snapshot_ref: str
    service: str
    repo: str
    commit: str
    schema_version: int
    extractor_name: str
    extractor_version: str
    config_digest: str
    content_digest: str
    preview: bool


@dataclass(frozen=True)
class SnapshotSelector:
    """Select a service's published commit or one exact snapshot reference."""

    service: str
    commit: str | None = None
    snapshot_ref: str | None = None

    def __post_init__(self) -> None:
        if (self.commit is None) == (self.snapshot_ref is None):
            raise ValueError("select exactly one of commit or snapshot_ref")


@dataclass(frozen=True)
class OperationIdentity:
    """The cross-snapshot identity of an operation, independent of its local ID."""

    provider: str
    protocol: str
    version: str | None = None
    method: str | None = None
    route: str | None = None
    name: str | None = None


@dataclass(frozen=True)
class QueryAccess:
    """An authenticated reader, purpose and source policy supplied by the host."""

    reader: str
    purpose: str
    authorize: Callable[[str, str, SnapshotVersion], bool]


class QueryStatus(str, Enum):
    NO_VERSION = "no_version"
    AMBIGUOUS_VERSION = "ambiguous_version"
    PARTIAL_COVERAGE = "partial_coverage"
    NO_DEPENDENCY = "no_dependency"
    COMPLETE = "complete"


@dataclass(frozen=True)
class RelationMatch:
    relation: dict
    source_operation: dict


@dataclass(frozen=True)
class QueryResult:
    status: QueryStatus
    snapshots: tuple[SnapshotVersion, ...] = ()
    operations: tuple[dict, ...] = ()
    matches: tuple[RelationMatch, ...] = ()
    coverage_gaps: tuple[dict, ...] = ()


def _operation_key(values: Iterable[str | None]) -> str:
    return json.dumps(tuple(values), separators=(",", ":"))


def _encode_document(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class SnapshotIndex:
    """A SQLite index with atomic imports and consistent multi-service reads."""

    def __init__(self, database: str | Path):
        self._db = sqlite3.connect(database, isolation_level=None)
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            database_version, = self._db.execute("PRAGMA user_version").fetchone()
            if database_version == 0:
                self._db.executescript(_SCHEMA)
            elif database_version != _INDEX_VERSION:
                raise ValueError(f"unsupported index database version {database_version}")
        except BaseException:
            self._db.close()
            raise

    def __enter__(self) -> "SnapshotIndex":
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        self._db.close()

    def import_snapshot(
        self, snapshot_ref: str, snapshot: object, *, preview: bool = False
    ) -> SnapshotVersion:
        """Validate and publish a snapshot, or return the same publication on retry."""
        if not isinstance(snapshot_ref, str) or not snapshot_ref:
            raise ValueError("snapshot_ref must be a nonempty string")
        if type(preview) is not bool:
            raise TypeError("preview must be a bool")

        data = deepcopy(snapshot)
        validate_snapshot(data)
        version = SnapshotVersion(
            snapshot_ref,
            data["service"],
            data["repo"],
            data["commit"],
            int(data["schema_version"]),
            data["extractor"]["name"],
            data["extractor"]["version"],
            data["config_digest"],
            data["content_digest"],
            preview,
        )
        # Keep the complete document, with the relations separated for indexed retrieval.
        relations = data.pop("relations")
        manifest = _encode_document(data)
        operations = {operation["id"]: operation for operation in data["operations"]}

        self._db.execute("BEGIN IMMEDIATE")
        with self._db:
            existing = self._db.execute(
                "SELECT content_digest, preview FROM snapshots WHERE snapshot_ref = ?",
                (snapshot_ref,),
            ).fetchone()
            if existing is not None:
                if existing != (version.content_digest, preview):
                    raise SnapshotConflictError(f"snapshot reference {snapshot_ref!r} is already used")
                return version
            self._db.execute(
                """INSERT INTO snapshots (
                    snapshot_ref, service, repo, commit_sha, schema_version,
                    extractor_name, extractor_version, config_digest, content_digest, preview,
                    manifest
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    snapshot_ref,
                    version.service,
                    version.repo,
                    version.commit,
                    version.schema_version,
                    version.extractor_name,
                    version.extractor_version,
                    version.config_digest,
                    version.content_digest,
                    preview,
                    manifest,
                ),
            )
            self._db.executemany(
                """INSERT INTO snapshot_relations (snapshot_ref, target_key, ordinal, body)
                   VALUES (?, ?, ?, ?)""",
                (
                    (
                        snapshot_ref,
                        _operation_key(
                            operations[relation["target"]["operation"]].get(field)
                            for field in _OPERATION_FIELDS
                        ),
                        ordinal,
                        _encode_document(relation),
                    )
                    for ordinal, relation in enumerate(relations)
                ),
            )
        return version

    def _authorized_versions(
        self, selector: SnapshotSelector, access: QueryAccess, *, released_only: bool = False
    ) -> tuple[SnapshotVersion, ...]:
        if selector.commit is not None:
            condition = "service = ? AND commit_sha = ? AND preview = 0"
            parameters = (selector.service, selector.commit)
        else:
            condition = "service = ? AND snapshot_ref = ? AND (preview = 0 OR ?)"
            parameters = (selector.service, selector.snapshot_ref, not released_only)

        rows = self._db.execute(
            f"""SELECT snapshot_ref, service, repo, commit_sha, schema_version,
                       extractor_name, extractor_version, config_digest, content_digest, preview
                FROM snapshots WHERE {condition} ORDER BY snapshot_ref""",
            parameters,
        )
        versions = (SnapshotVersion(*row[:-1], bool(row[-1])) for row in rows)
        return tuple(
            version
            for version in versions
            if access.authorize(access.reader, access.purpose, version) is True
        )

    def query(
        self,
        selectors: Iterable[SnapshotSelector],
        *,
        access: QueryAccess,
        operation: OperationIdentity | None = None,
        direction: str | None = None,
        path: Sequence[str | None] | None = None,
    ) -> tuple[QueryResult, ...]:
        """Return one authorized result per selector, in the order received.

        An operation limits the results to its incoming relations. With no
        operation, return the selected service's own operation catalog.
        """
        field_path = None
        if direction is not None or path is not None:
            if operation is None or direction not in ("input", "output") or not path:
                raise ValueError("a field query requires an operation, direction and nonempty path")
            if isinstance(path, str) or not isinstance(path, Sequence):
                raise ValueError("path must be a sequence of segments")
            field_path = tuple(path)
            if any(item is not None and not isinstance(item, str) for item in field_path):
                raise ValueError("path must contain string segments or None")

        target_key = None
        if operation is not None:
            target_key = _operation_key(getattr(operation, field) for field in _OPERATION_FIELDS)
        self._db.execute("BEGIN")
        with self._db:
            return tuple(
                self._query_one(selector, access, target_key, direction, field_path)
                for selector in selectors
            )

    def _query_one(
        self,
        selector: SnapshotSelector,
        access: QueryAccess,
        target_key: str | None,
        direction: str | None,
        field_path: tuple[str | None, ...] | None,
    ) -> QueryResult:
        versions = self._authorized_versions(selector, access)
        if not versions:
            return QueryResult(QueryStatus.NO_VERSION)
        if len(versions) > 1:
            return QueryResult(QueryStatus.AMBIGUOUS_VERSION, versions)

        version = versions[0]
        manifest, = self._db.execute(
            "SELECT manifest FROM snapshots WHERE snapshot_ref = ?", (version.snapshot_ref,)
        ).fetchone()
        snapshot = json.loads(manifest)
        gaps = tuple(snapshot["coverage_gaps"])
        status = QueryStatus.PARTIAL_COVERAGE if gaps else QueryStatus.COMPLETE
        if target_key is None:
            operations = tuple(
                operation for operation in snapshot["operations"]
                if operation["provider"] == version.service
            )
            return QueryResult(status, versions, operations=operations, coverage_gaps=gaps)

        operations = {operation["id"]: operation for operation in snapshot["operations"]}
        rows = self._db.execute(
            """SELECT body FROM snapshot_relations
               WHERE snapshot_ref = ? AND target_key = ? ORDER BY ordinal""",
            (version.snapshot_ref, target_key),
        )
        matches = []
        for (body,) in rows:
            relation = json.loads(body)
            target = relation["target"]
            if direction is not None and (
                target.get("direction") != direction or tuple(target["path"]) != field_path
            ):
                continue
            matches.append(RelationMatch(relation, operations[relation["source"]["operation"]]))
        if not matches and not gaps:
            status = QueryStatus.NO_DEPENDENCY
        return QueryResult(status, versions, matches=tuple(matches), coverage_gaps=gaps)

    def resolve_deployment(
        self,
        deployments: Iterable[Deployment],
        *,
        access: QueryAccess,
        environment: str,
        service: str,
        at: datetime,
        instance_id: str | None = None,
        artifact_id: str | None = None,
    ) -> DeploymentResolution:
        """Resolve caller-authorized deployment records and check snapshot access."""

        def snapshot_ready(ref: str) -> bool:
            selector = SnapshotSelector(service, snapshot_ref=ref)
            return bool(self._authorized_versions(selector, access, released_only=True))

        self._db.execute("BEGIN")
        with self._db:
            return resolve_deployment(
                deployments,
                environment=environment,
                service=service,
                at=at,
                instance_id=instance_id,
                artifact_id=artifact_id,
                snapshot_exists=snapshot_ready,
            )
