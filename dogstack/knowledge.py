"""Scope the snapshot index to explicitly shared evidence and current reader access."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from dogstack.index import QueryAccess, SnapshotIndex, SnapshotSelector, SnapshotVersion


@dataclass(frozen=True)
class ReaderScope:
    """Identity established by the product backend after authentication."""

    tenant_id: str
    project_id: str
    workspace_id: str
    user_id: str


@dataclass(frozen=True)
class TenantBinding:
    tenant_id: str
    project_id: str
    workspace_ids: tuple[str, ...]


@dataclass(frozen=True)
class Dataset:
    dataset_id: str
    owner: str
    service: str
    repo: str
    snapshot_refs: tuple[str, ...]
    readers: tuple[tuple[str, str], ...]  # (tenant_id, purpose)


class KnowledgeMatrix:
    """Approved tenant mappings and read grants for exact snapshot publications."""

    def __init__(self, tenants: Iterable[TenantBinding], datasets: Iterable[Dataset]):
        self._bindings: dict[str, tuple[str, frozenset[str]]] = {}
        projects: set[str] = set()
        for tenant in tenants:
            workspaces = frozenset(tenant.workspace_ids)
            if not tenant.tenant_id or not tenant.project_id or not workspaces or "" in workspaces:
                raise ValueError("tenant, Project and Workspace identifiers are required")
            if tenant.tenant_id in self._bindings or tenant.project_id in projects:
                raise ValueError("tenant and Project mappings must be one-to-one")
            self._bindings[tenant.tenant_id] = (tenant.project_id, workspaces)
            projects.add(tenant.project_id)

        self._readers: dict[tuple[str, str, str], frozenset[tuple[str, str]]] = {}
        dataset_ids: set[str] = set()
        for dataset in datasets:
            if not all((dataset.dataset_id, dataset.owner, dataset.service, dataset.repo)):
                raise ValueError("dataset ID, owner, service and repository are required")
            if dataset.dataset_id in dataset_ids or not dataset.snapshot_refs:
                raise ValueError("every dataset needs a unique ID and at least one snapshot")
            readers = frozenset((tenant, purpose) for tenant, purpose in dataset.readers)
            if any(tenant not in self._bindings or not purpose for tenant, purpose in readers):
                raise ValueError("dataset readers need a mapped tenant and an explicit purpose")
            for ref in dataset.snapshot_refs:
                key = (dataset.service, dataset.repo, ref)
                if not ref or key in self._readers:
                    raise ValueError("every snapshot publication needs a unique dataset binding")
                self._readers[key] = readers
            dataset_ids.add(dataset.dataset_id)

    def allows(self, scope: ReaderScope, purpose: str, version: SnapshotVersion) -> bool:
        binding = self._bindings.get(scope.tenant_id)
        if binding is None or not scope.user_id:
            return False
        project, workspaces = binding
        if scope.project_id != project or scope.workspace_id not in workspaces:
            return False
        readers = self._readers.get((version.service, version.repo, version.snapshot_ref), ())
        return (scope.tenant_id, purpose) in readers


def knowledge_access(
    scope: ReaderScope,
    purpose: str,
    *,
    current_matrix: Callable[[], KnowledgeMatrix | None],
    authorize_reader: Callable[[ReaderScope, str, SnapshotVersion], bool],
) -> QueryAccess:
    """Consult the live matrix and host source policy on every index lookup."""

    def authorize(reader: str, use: str, version: SnapshotVersion) -> bool:
        matrix = current_matrix()
        return (
            reader == scope.user_id and use == purpose
            and matrix is not None and matrix.allows(scope, use, version)
            and authorize_reader(scope, use, version) is True
        )

    return QueryAccess(scope.user_id, purpose, authorize)


@dataclass(frozen=True)
class EvidencePin:
    service: str
    snapshot_ref: str
    content_digest: str

    @classmethod
    def from_version(cls, version: SnapshotVersion) -> "EvidencePin":
        return cls(version.service, version.snapshot_ref, version.content_digest)


def evidence_is_readable(
    index: SnapshotIndex, pins: Iterable[EvidencePin], *, access: QueryAccess
) -> bool:
    """Recheck all pins, including cached references, before using derived results."""
    expected = tuple(pins)
    readings = index.query(
        (SnapshotSelector(pin.service, snapshot_ref=pin.snapshot_ref) for pin in expected),
        access=access,
    )
    return all(
        len(result.snapshots) == 1 and EvidencePin.from_version(result.snapshots[0]) == pin
        for pin, result in zip(expected, readings)
    )
