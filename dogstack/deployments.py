"""Resolve deployed artifacts and their evidence at a point in time."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum


def _as_utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field} must be a datetime")
    if value.utcoffset() is None:
        raise ValueError(f"{field} must include a time zone")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Deployment:
    """An activation interval with an inclusive start and an exclusive end.

    Each activation, including a rollback, has its own interval. Close a
    replaced interval at the cutover. An absent end marks an open interval.
    An absent snapshot reference means the artifact awaits an association.
    """

    environment: str
    service: str
    release_id: str
    artifact_id: str
    effective_from: datetime
    effective_until: datetime | None = None
    snapshot_ref: str | None = None
    instance_id: str | None = None

    def __post_init__(self) -> None:
        start = _as_utc(self.effective_from, "effective_from")
        object.__setattr__(self, "effective_from", start)
        if self.effective_until is not None:
            end = _as_utc(self.effective_until, "effective_until")
            if end <= start:
                raise ValueError("effective_until must be after effective_from")
            object.__setattr__(self, "effective_until", end)


class ResolutionStatus(str, Enum):
    NO_DEPLOYMENT = "no_deployment"
    AMBIGUOUS = "ambiguous"
    PENDING_SNAPSHOT = "pending_snapshot"
    RESOLVED = "resolved"


@dataclass(frozen=True)
class DeploymentCandidate:
    deployment: Deployment
    snapshot_ready: bool


@dataclass(frozen=True)
class DeploymentResolution:
    status: ResolutionStatus
    reason: str
    candidates: tuple[DeploymentCandidate, ...] = ()


def resolve_deployment(
    deployments: Iterable[Deployment],
    *,
    environment: str,
    service: str,
    at: datetime,
    instance_id: str | None = None,
    artifact_id: str | None = None,
    snapshot_exists: Callable[[str], bool] | None = None,
) -> DeploymentResolution:
    """Resolve intervals for an aware timestamp and exact identifier filters.

    ``snapshot_exists`` receives each distinct matching reference as supplied.
    It confirms the referenced snapshot is available to read. Without a
    checker, snapshot availability remains pending. Multiple replicas of the
    same artifact and snapshot resolve to one version with all matching
    intervals retained as candidates.
    """
    instant = _as_utc(at, "at")
    matches = tuple(
        dict.fromkeys(
            deployment
            for deployment in deployments
            if deployment.environment == environment
            and deployment.service == service
            and (instance_id is None or deployment.instance_id == instance_id)
            and (artifact_id is None or deployment.artifact_id == artifact_id)
            and deployment.effective_from <= instant
            and (deployment.effective_until is None or instant < deployment.effective_until)
        )
    )
    if not matches:
        return DeploymentResolution(
            ResolutionStatus.NO_DEPLOYMENT,
            "No deployment covers the requested time and identifiers.",
        )

    references = dict.fromkeys(deployment.snapshot_ref for deployment in matches)
    availability = {
        ref: ref is not None and snapshot_exists is not None and snapshot_exists(ref)
        for ref in references
    }
    candidates = tuple(
        DeploymentCandidate(deployment, availability[deployment.snapshot_ref])
        for deployment in matches
    )

    if len({deployment.artifact_id for deployment in matches}) > 1:
        status = ResolutionStatus.AMBIGUOUS
        reason = "Overlapping deployment intervals contain multiple artifacts."
    elif len(references) > 1:
        status = ResolutionStatus.AMBIGUOUS
        reason = "Matching deployments have different snapshot associations for the artifact."
    elif not candidates[0].snapshot_ready:
        status = ResolutionStatus.PENDING_SNAPSHOT
        reason = "Deployment evidence is awaiting an available snapshot."
    else:
        status = ResolutionStatus.RESOLVED
        reason = "The matching deployments point to the same available snapshot."

    return DeploymentResolution(status, reason, candidates)
